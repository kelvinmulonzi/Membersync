from flask import Flask, render_template, request, redirect, url_for, Response, session, flash, g, send_file, jsonify
from werkzeug.security import generate_password_hash, check_password_hash
import sqlite3
import os
import qrcode
from datetime import datetime, timedelta, date
from collections import defaultdict
import calendar
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import threading
import time
from twilio.rest import Client
import schedule
from datetime import datetime
from flask_babel import Babel, _, get_locale, ngettext
import json
from flask_babel import Babel
import re
from urllib.parse import quote
from dotenv import load_dotenv
from functools import wraps
import tempfile
from email.mime.base import MIMEBase
from email import encoders
from werkzeug.utils import secure_filename
from PIL import Image
import io
import base64
import secrets
import hashlib
from PIL import Image, ImageDraw, ImageFont

load_dotenv()  # Load from .env file

# Photos are stored directly in static/uploads/
UPLOAD_FOLDER = 'static/uploads'
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif'}
MAX_FILE_SIZE = 5 * 1024 * 1024  # 5MB

app = Flask(__name__)
app.secret_key = os.getenv('SECRET_KEY', 'your_secret_key_here')  # Use environment variable

DATABASE = 'database.db'

# Email Configuration
SMTP_SERVER = 'smtp.gmail.com'
SMTP_PORT = 587
EMAIL_ADDRESS = os.getenv('EMAIL_ADDRESS', 'htankeu1@gmail.com')
EMAIL_PASSWORD = os.getenv('EMAIL_PASSWORD', 'cuyc gvoo pfwj znta')

# Twilio Configuration (optional for SMS)
TWILIO_ACCOUNT_SID = os.getenv('TWILIO_ACCOUNT_SID', 'your-twilio-sid')
TWILIO_AUTH_TOKEN = os.getenv('TWILIO_AUTH_TOKEN', 'your-twilio-token')
TWILIO_PHONE_NUMBER = os.getenv('TWILIO_PHONE_NUMBER', 'your-twilio-phone')

# Global Admin Secret Key
GLOBAL_ADMIN_SECRET = os.getenv('GLOBAL_ADMIN_SECRET', 'super_secret_key_change_me')

# ============================================================================
# DATABASE CONNECTION AND INITIALIZATION
# ============================================================================

def get_db():
    """Get database connection with proper configuration"""
    if 'db' not in g:
        g.db = sqlite3.connect(DATABASE, timeout=20.0)
        g.db.row_factory = sqlite3.Row
        g.db.execute('PRAGMA journal_mode=WAL;')
        g.db.execute('PRAGMA busy_timeout=20000;')
    return g.db

@app.teardown_appcontext
def close_db(error):
    """Properly close database connection"""
    db = g.pop('db', None)
    if db is not None:
        try:
            db.close()
        except Exception as e:
            print(f"Error closing database: {e}")

# Create folders
os.makedirs('static/qr_codes', exist_ok=True)

# ============================================================================
# AUTHORIZATION HELPER FUNCTIONS
# ============================================================================

def is_global_superadmin():
    """Check if current user is a global superadmin"""
    return (session.get('is_global_superadmin') == 1 and 
            session.get('organization_id') == 1)

def is_org_superadmin():
    """Check if current user is an organization superadmin"""
    return session.get('is_superadmin') == 1

def get_user_organization_id():
    """Get current user's organization ID"""
    return session.get('organization_id')

def can_access_organization(target_org_id):
    """Check if current user can access a specific organization"""
    if is_global_superadmin():
        return True
    
    if is_org_superadmin() or session.get('is_admin'):
        return get_user_organization_id() == target_org_id
    
    return False

def can_access_member(membership_id):
    """Check if current user can access a specific member
    
    Access is granted if:
    1. User is a global superadmin or admin, OR
    2. User is in the same organization as the member
    """
    try:
        db = get_db()
        cursor = db.cursor()
        
        # Get member's organization
        cursor.execute("""
            SELECT m.organization_id, o.status as org_status 
            FROM members m
            LEFT JOIN organizations o ON m.organization_id = o.id
            WHERE m.membership_id = ?
        """, (membership_id,))
        
        row = cursor.fetchone()
        
        if not row:
            return False  # Member not found
        
        member_org_id = row[0] if isinstance(row, tuple) else row['organization_id']
        
        # Global superadmin and admins can access any member
        if is_global_superadmin() or session.get('is_admin'):
            return True
            
        # Organization users can access any member in their organization
        if get_user_organization_id() == member_org_id:
            return True
            
        return False
        
    except Exception as e:
        print(f"Error checking member access: {e}")
        return False

def get_accessible_organizations():
    """Get list of organizations current user can access"""
    if is_global_superadmin():
        db = get_db()
        cursor = db.cursor()
        cursor.execute('SELECT * FROM organizations ORDER BY name')
        return cursor.fetchall()
    
    elif is_org_superadmin():
        db = get_db()
        cursor = db.cursor()
        cursor.execute('SELECT * FROM organizations WHERE id = ?', 
                      (get_user_organization_id(),))
        return cursor.fetchall()
    
    return []

# ============================================================================
# DATABASE QUERY FILTERS
# ============================================================================

def get_members_query_filter():
    """Get WHERE clause for filtering members based on user access level"""
    if is_global_superadmin():
        return "", ()
    elif is_org_superadmin():
        return "WHERE m.organization_id = ?", (get_user_organization_id(),)
    return "WHERE 1=0", ()

def get_payments_query_filter():
    """Get WHERE clause for filtering payments based on user access level"""
    if is_global_superadmin():
        return "", ()
    elif is_org_superadmin():
        return "WHERE p.organization_id = ?", (get_user_organization_id(),)
    return "WHERE 1=0", ()

def get_organizations_query_filter():
    """Get WHERE clause for filtering organizations based on user access level"""
    if is_global_superadmin():
        return "", ()
    elif is_org_superadmin():
        return "WHERE o.id = ?", (get_user_organization_id(),)
    return "WHERE 1=0", ()

def get_notifications_query_filter():
    """Get WHERE clause for filtering notifications based on user access level"""
    if is_global_superadmin():
        return "", ()
    elif is_org_superadmin():
        return "WHERE n.organization_id = ?", (get_user_organization_id(),)
    return "WHERE 1=0", ()

def add_photo_column_to_members():
    """Add photo column to members table if it doesn't exist"""
    try:
        with sqlite3.connect(DATABASE, timeout=20.0) as conn:
            cursor = conn.cursor()
            
            # Check if photo column exists
            cursor.execute("PRAGMA table_info(members)")
            columns = [column[1] for column in cursor.fetchall()]
            
            if 'photo_filename' not in columns:
                print("Adding 'photo_filename' column to members table...")
                cursor.execute('ALTER TABLE members ADD COLUMN photo_filename TEXT')
                conn.commit()
                print("✅ Photo column added successfully!")
                return True
            else:
                print("ℹ️ Photo column already exists")
                return True
                
    except Exception as e:
        print(f"❌ Error adding photo column: {e}")
        return False

# ============================================================================
# DATABASE INITIALIZATION
# ============================================================================

def init_db():
    """Initialize database with proper connection handling and organization_id support"""
    try:
        db_exists = os.path.exists(DATABASE)
        
        with sqlite3.connect(DATABASE, timeout=20.0) as conn:
            conn.execute('PRAGMA journal_mode=WAL;')
            conn.execute('PRAGMA foreign_keys=ON;')
            cursor = conn.cursor()
            
            # Check if this is an existing database with data
            if db_exists:
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
                tables = [row[0] for row in cursor.fetchall()]
                
                if 'members' in tables and 'organizations' in tables and 'users' in tables:
                    # Check if we have data in members table
                    cursor.execute("SELECT COUNT(*) FROM members")
                    member_count = cursor.fetchone()[0]
                    if member_count > 0:
                        print(f"ℹ️  Found existing database with {member_count} members. Preserving data...")
            
            # ORGANIZATIONS (top-level entities)
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS organizations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT UNIQUE NOT NULL,
                    industry TEXT,
                    status TEXT DEFAULT 'active',  
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            ''')

            # LOCATIONS (optional: stores, branches)
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS locations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    organization_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    address TEXT,
                    city TEXT,
                    state TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE,
                    UNIQUE(name, organization_id)
                )
            ''')

            # USERS (admins or managers)
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL,
                    email TEXT,
                    password_hash TEXT NOT NULL,
                    organization_id INTEGER NOT NULL,
                    is_admin INTEGER DEFAULT 0,
                    is_superadmin INTEGER DEFAULT 0,
                    is_global_superadmin INTEGER DEFAULT 0,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE,
                    UNIQUE(username, organization_id)
                )
            ''')

            # MEMBERS (customers/members)
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS members (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    membership_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    email TEXT,
                    phone TEXT,
                    membership_type TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    expiration_date TEXT,
                    status TEXT DEFAULT 'active',
                    payment_status TEXT DEFAULT 'Unpaid',
                    notification_sent TEXT DEFAULT 'no',
                    organization_id INTEGER NOT NULL,
                    location_id INTEGER,
                    photo_filename TEXT,
                    FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE,
                    FOREIGN KEY (location_id) REFERENCES locations(id) ON DELETE SET NULL,
                    UNIQUE(membership_id, organization_id)
                )
            ''')

            # PAYMENTS (payment records)
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS payments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    membership_id TEXT NOT NULL,
                    amount REAL NOT NULL,
                    original_amount REAL,
                    discount_amount REAL DEFAULT 0,
                    date TEXT DEFAULT CURRENT_TIMESTAMP,
                    notes TEXT,
                    payment_type TEXT DEFAULT 'membership_fee',
                    discount_code TEXT,
                    organization_id INTEGER NOT NULL,
                    FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE,
                    FOREIGN KEY (membership_id, organization_id) REFERENCES members(membership_id, organization_id) ON DELETE CASCADE
                )
            ''')

            # DISCOUNTS (discount codes)
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS discounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT NOT NULL,
                    description TEXT,
                    discount_type TEXT NOT NULL,
                    discount_value REAL NOT NULL,
                    min_amount REAL DEFAULT 0,
                    max_uses INTEGER DEFAULT NULL,
                    current_uses INTEGER DEFAULT 0,
                    start_date TEXT,
                    end_date TEXT,
                    status TEXT DEFAULT 'active',
                    organization_id INTEGER NOT NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE,
                    UNIQUE(code, organization_id)
                )
            ''')

            # DISCOUNT_USAGE (track discount usage)
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS discount_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    discount_id INTEGER NOT NULL,
                    membership_id TEXT NOT NULL,
                    amount_saved REAL NOT NULL,
                    organization_id INTEGER NOT NULL,
                    used_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (discount_id) REFERENCES discounts(id) ON DELETE CASCADE,
                    FOREIGN KEY (membership_id, organization_id) REFERENCES members(membership_id, organization_id) ON DELETE CASCADE,
                    FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE
                )
            ''')

            # NOTIFICATIONS (notification history)
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    membership_id TEXT NOT NULL,
                    type TEXT NOT NULL,
                    message TEXT NOT NULL,
                    sent_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    status TEXT DEFAULT 'sent',
                    organization_id INTEGER NOT NULL,
                    FOREIGN KEY (membership_id, organization_id) REFERENCES members(membership_id, organization_id) ON DELETE CASCADE,
                    FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE
                )
            ''')

            # SETTINGS (organization-specific settings)
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS settings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    setting_key TEXT NOT NULL,
                    setting_value TEXT NOT NULL,
                    organization_id INTEGER NOT NULL,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE,
                    UNIQUE(setting_key, organization_id)
                )
            ''')

            # GLOBAL_SETTINGS (system-wide settings)
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS global_settings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    setting_key TEXT UNIQUE NOT NULL,
                    setting_value TEXT NOT NULL,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            ''')

            # SCHEDULED_TASKS table
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS scheduled_tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_name TEXT NOT NULL,
                    task_type TEXT NOT NULL,
                    message_content TEXT NOT NULL,
                    schedule_time TEXT,
                    status TEXT DEFAULT 'active',
                    organization_id INTEGER,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE
                )
            ''')

            # Create Global Admin Organization (ID = 1) if it doesn't exist
            cursor.execute('''
                INSERT OR IGNORE INTO organizations (id, name, industry)
                VALUES (1, 'Global System Administration', 'System Management')
            ''')

            # Create Global Superadmin User if it doesn't exist
            cursor.execute('''
                SELECT id FROM users
                WHERE username = ? AND organization_id = 1
            ''', ('globaladmin',))

            if not cursor.fetchone():
                try:
                    cursor.execute('''
                        INSERT INTO users (username, email, password_hash, organization_id, is_admin, is_superadmin, is_global_superadmin)
                        VALUES (?, ?, ?, 1, 1, 1, 1)
                    ''', ('globaladmin', 'admin@system.local',
                          generate_password_hash('ChangeMe123!')))

                    print("=" * 60)
                    print("🚀 INITIAL GLOBAL SUPERADMIN CREATED")
                    print("=" * 60)
                    print("Username: globaladmin")
                    print("Password: ChangeMe123!")
                    print("Organization: Global System Administration")
                    print("=" * 60)
                    print("⚠️  IMPORTANT: Change this password immediately!")
                    print("=" * 60)
                except sqlite3.IntegrityError as e:
                    print(f"⚠️  Global admin already exists or conflict: {e}")

            conn.commit()
            print("✅ Database initialized successfully with superadmin support")
            # Password reset tokens table
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS password_reset_tokens (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    email TEXT NOT NULL,
                    token TEXT UNIQUE NOT NULL,
                    expires_at TEXT NOT NULL,
                    used INTEGER DEFAULT 0,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                )
            ''')
            
            conn.commit()
            print("✅ Password reset tokens table initialized")
            # Create index for faster token lookups
            cursor.execute('''
                CREATE INDEX IF NOT EXISTS idx_password_reset_token ON password_reset_tokens(token)
            ''')

            # Create index for cleanup of expired tokens
            cursor.execute('''
                CREATE INDEX IF NOT EXISTS idx_password_reset_expires ON password_reset_tokens(expires_at)
            ''')

            cursor.execute('''
                CREATE TABLE IF NOT EXISTS prepaid_balances (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    membership_id TEXT NOT NULL,
                    organization_id INTEGER NOT NULL,
                    current_balance REAL DEFAULT 0.0,
                    total_recharged REAL DEFAULT 0.0,
                    total_spent REAL DEFAULT 0.0,
                    total_bonus_earned REAL DEFAULT 0.0,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (membership_id, organization_id) REFERENCES members(membership_id, organization_id) ON DELETE CASCADE,
                    FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE,
                    UNIQUE(membership_id, organization_id)
                )
            ''')

            # PREPAID_TRANSACTIONS table - tracks all recharge and usage transactions
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS prepaid_transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    membership_id TEXT NOT NULL,
                    organization_id INTEGER NOT NULL,
                    transaction_type TEXT NOT NULL, -- 'recharge', 'usage', 'bonus'
                    amount REAL NOT NULL,
                    bonus_amount REAL DEFAULT 0.0,
                    bonus_percentage REAL DEFAULT 0.0,
                    balance_before REAL NOT NULL,
                    balance_after REAL NOT NULL,
                    description TEXT,
                    admin_user_id INTEGER,
                    transaction_date TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (membership_id, organization_id) REFERENCES members(membership_id, organization_id) ON DELETE CASCADE,
                    FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE,
                    FOREIGN KEY (admin_user_id) REFERENCES users(id) ON DELETE SET NULL
                )
            ''')

            # PREPAID_BONUS_TIERS table - configurable bonus tiers per organization
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS prepaid_bonus_tiers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    organization_id INTEGER NOT NULL,
                    tier_name TEXT NOT NULL,
                    min_amount REAL NOT NULL,
                    max_amount REAL,
                    bonus_percentage REAL NOT NULL,
                    is_active INTEGER DEFAULT 1,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE
                )
            ''')

            cursor.execute('''
                CREATE TABLE IF NOT EXISTS checkins (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    membership_id TEXT NOT NULL,
                    organization_id INTEGER NOT NULL,
                    checkin_time TEXT DEFAULT CURRENT_TIMESTAMP,
                    checkout_time TEXT,
                    status TEXT DEFAULT 'checked_in',
                    service_type TEXT,
                    location_id INTEGER,
                    notes TEXT,
                    admin_user_id INTEGER,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (membership_id, organization_id) REFERENCES members(membership_id, organization_id) ON DELETE CASCADE,
                    FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE,
                    FOREIGN KEY (location_id) REFERENCES locations(id) ON DELETE SET NULL,
                    FOREIGN KEY (admin_user_id) REFERENCES users(id) ON DELETE SET NULL
                )
            ''')

            # Create indexes for better performance
            cursor.execute('''
                CREATE INDEX IF NOT EXISTS idx_checkins_member_org
                ON checkins(membership_id, organization_id)
            ''')

            cursor.execute('''
                CREATE INDEX IF NOT EXISTS idx_checkins_date
                ON checkins(date(checkin_time))
            ''')

            cursor.execute('''
                CREATE INDEX IF NOT EXISTS idx_checkins_status
                ON checkins(status)
            ''')

            # Create check-in settings table
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS checkin_settings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    organization_id INTEGER NOT NULL,
                    require_checkout INTEGER DEFAULT 0,
                    auto_checkout_hours INTEGER DEFAULT 24,
                    allow_multiple_checkins INTEGER DEFAULT 0,
                    require_service_type INTEGER DEFAULT 0,
                    send_checkin_notifications INTEGER DEFAULT 1,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE,
                    UNIQUE(organization_id)
                )
            ''')

            # Create service types table for customizable services
            print("🏷️  Creating service_types table...")
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS service_types (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    organization_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    description TEXT,
                    color TEXT DEFAULT '#007bff',
                    is_active INTEGER DEFAULT 1,
                    sort_order INTEGER DEFAULT 0,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE,
                    UNIQUE(name, organization_id)
                )
            ''')

            # Create check-in analytics table for daily summaries
            print("📊 Creating checkin_analytics table...")
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS checkin_analytics (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    organization_id INTEGER NOT NULL,
                    date TEXT NOT NULL,
                    total_checkins INTEGER DEFAULT 0,
                    unique_members INTEGER DEFAULT 0,
                    peak_hour INTEGER,
                    avg_duration_minutes INTEGER DEFAULT 0,
                    most_used_service TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE,
                    UNIQUE(organization_id, date)
                )
            ''')

            # Insert default service types for each organization
            print("🎯 Adding default service types...")
            cursor.execute('SELECT id, name FROM organizations')
            organizations = cursor.fetchall()

            default_services = [
                ('Gym', 'General gym and fitness equipment', '#28a745'),
                ('Pool', 'Swimming pool and aquatic activities', '#17a2b8'),
                ('Spa', 'Spa and wellness services', '#6f42c1'),
                ('Classes', 'Group fitness and training classes', '#fd7e14'),
                ('Meeting', 'Business meetings and conferences', '#6c757d'),
                ('Event', 'Special events and functions', '#e83e8c'),
                ('Consultation', 'Personal consultations and appointments', '#20c997'),
                ('Other', 'Other services not listed above', '#6c757d')
            ]

            for org_id, org_name in organizations:
                print(f"   📝 Adding services for {org_name}...")
                for i, (service_name, description, color) in enumerate(default_services):
                    try:
                        cursor.execute('''
                            INSERT OR IGNORE INTO service_types
                            (organization_id, name, description, color, sort_order)
                            VALUES (?, ?, ?, ?, ?)
                        ''', (org_id, service_name, description, color, i))
                    except sqlite3.IntegrityError:
                        pass  # Service already exists

            # Create default settings for each organization
            print("⚙️  Creating default check-in settings...")
            for org_id, org_name in organizations:
                cursor.execute('''
                    INSERT OR IGNORE INTO checkin_settings (organization_id)
                    VALUES (?)
                ''', (org_id,))

            # Add check-in related columns to notifications table if they don't exist
            print("🔔 Updating notifications table...")
            cursor.execute("PRAGMA table_info(notifications)")
            notification_columns = [column[1] for column in cursor.fetchall()]

            if 'checkin_id' not in notification_columns:
                cursor.execute('ALTER TABLE notifications ADD COLUMN checkin_id INTEGER')
                cursor.execute('''
                    CREATE INDEX IF NOT EXISTS idx_notifications_checkin
                    ON notifications(checkin_id)
                ''')

            conn.commit()

            # Verify the migration
            print("✅ Verifying migration...")

            # Check if all tables were created
            required_tables = ['checkins', 'checkin_settings', 'service_types', 'checkin_analytics']
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
            existing_tables = [row[0] for row in cursor.fetchall()]

            missing_tables = [table for table in required_tables if table not in existing_tables]
            if missing_tables:
                print(f"❌ Missing tables: {missing_tables}")
                return False

            # Check data counts
            cursor.execute('SELECT COUNT(*) FROM service_types')
            service_count = cursor.fetchone()[0]

            cursor.execute('SELECT COUNT(*) FROM checkin_settings')
            settings_count = cursor.fetchone()[0]

            print(f"📊 Migration Summary:")
            print(f"   • Service types created: {service_count}")
            print(f"   • Organization settings: {settings_count}")
            print(f"   • All required tables: ✅")
            print(f"   • All indexes created: ✅")

            return True

            conn.commit()
            print("✅ Prepaid card tables created successfully!")
            return True

    except sqlite3.Error as e:
        print(f"❌ Database error during migration: {e}")
        return False
    except Exception as e:
        print(f"❌ Unexpected error during migration: {e}")
        return False

    except Exception as e:
        print(f"❌ Error initializing database: {e}")
        raise
        print(f"❌ Error creating prepaid tables: {e}")
        return False

# ============================================================================
# DECORATORS FOR ACCESS CONTROL
# ============================================================================

def require_login(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            flash('Please log in to access this page.', 'error')
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

def require_global_superadmin(f):
    """Decorator to require global superadmin privileges"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not is_global_superadmin():
            flash('Access denied. Global superadmin privileges required.', 'danger')
            return redirect(url_for('dashboard'))
        return f(*args, **kwargs)
    return decorated_function

def require_superadmin(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not is_org_superadmin():
            flash('Access denied. Superadmin privileges required.', 'error')
            return redirect(url_for('dashboard'))
        return f(*args, **kwargs)
    return decorated_function

def require_admin(f):
    """Decorator to require admin privileges (org admin or global superadmin)"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        is_admin = session.get('is_admin', False)
        is_global_superadmin_user = session.get('is_global_superadmin', False)
        
        if not (is_admin or is_global_superadmin_user):
            flash('Access denied. Administrator privileges required.', 'danger')
            return redirect(url_for('dashboard'))
        return f(*args, **kwargs)
    return decorated_function


def require_member_access(f):
    """Fixed decorator to ensure user has access to the requested member"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        # Get membership_id from route parameters
        membership_id = kwargs.get('membership_id')
        if not membership_id:
            # Try to get from URL path
            from flask import request
            path_parts = request.path.split('/')
            if len(path_parts) > 2:
                membership_id = path_parts[-1]  # Get last part of path
        
        if not membership_id:
            flash('Member ID not provided.', 'danger')
            return redirect(url_for('members'))
        
        # Check access
        if not can_access_member(membership_id):
            flash('Access denied to this member.', 'danger')
            return redirect(url_for('members'))
                
        return f(*args, **kwargs)
    return decorated_function

def require_organization_access(f):
    """Decorator to ensure user has access to the requested organization"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        org_id = kwargs.get('org_id')
        
        if not org_id:
            flash('Organization ID not provided.', 'danger')
            return redirect(url_for('dashboard'))

        if not can_access_organization(org_id):
            flash('Access denied to this organization.', 'danger')
            return redirect(url_for('dashboard'))

        return f(*args, **kwargs)
    return decorated_function

# ========================================================================
# Create upload directories
# =======================================================================


os.makedirs(UPLOAD_FOLDER, exist_ok=True)

def allowed_file(filename):
    """Check if file extension is allowed"""
    return '.' in filename and \
           filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

def process_and_save_photo(file, membership_id):
    """Process and save member photo"""
    if file and allowed_file(file.filename):
        try:
            # Open image using PIL
            image = Image.open(file.stream)

            # Convert to RGB if necessary
            if image.mode in ('RGBA', 'P'):
                image = image.convert('RGB')

            # Resize image to standard size (300x400) while maintaining aspect ratio
            image.thumbnail((300, 400), Image.Resampling.LANCZOS)

            # Create a new image with white background
            new_image = Image.new('RGB', (300, 400), (255, 255, 255))

            # Calculate position to center the image
            x = (300 - image.width) // 2
            y = (400 - image.height) // 2

            # Paste the resized image onto the white background
            new_image.paste(image, (x, y))

            # Save the processed image
            filename = f"{membership_id}.jpg"
            filepath = os.path.join(UPLOAD_FOLDER, filename)
            new_image.save(filepath, 'JPEG', quality=85, optimize=True)

            return filename
        except Exception as e:
            print(f"Error processing photo: {e}")
            return None
    return None

def delete_member_photo(membership_id):
    """Delete member photo file"""
    try:
        filename = f"{membership_id}.jpg"
        filepath = os.path.join(UPLOAD_FOLDER, filename)
        if os.path.exists(filepath):
            os.remove(filepath)
            return True
    except Exception as e:
        print(f"Error deleting photo: {e}")
    return False


# ============================================================================
# UTILITY FUNCTIONS
# ============================================================================

def add_member_safe(membership_id, name, email, phone, membership_type, organization_id, location_id=None):
    """Safely add a member with proper conflict handling for membership_id"""
    try:
        with sqlite3.connect(DATABASE, timeout=20.0) as conn:
            cursor = conn.cursor()

            cursor.execute('''
                SELECT id FROM members
                WHERE membership_id = ? AND organization_id = ?
            ''', (membership_id, organization_id))

            if cursor.fetchone():
                raise ValueError(f"Membership ID '{membership_id}' already exists for this organization")

            cursor.execute('''
                INSERT INTO members
                (membership_id, name, email, phone, membership_type, organization_id, location_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            ''', (membership_id, name, email, phone, membership_type, organization_id, location_id))

            conn.commit()
            return cursor.lastrowid

    except sqlite3.IntegrityError as e:
        raise ValueError(f"Database constraint violation: {e}")
    except Exception as e:
        raise Exception(f"Error adding member: {e}")

def get_members_by_organization(organization_id):
    """Get all members for a specific organization"""
    try:
        with sqlite3.connect(DATABASE, timeout=20.0) as conn:
            cursor = conn.cursor()

            cursor.execute('''
                SELECT
                    m.id,
                    m.membership_id,
                    m.name,
                    m.email,
                    m.phone,
                    m.membership_type,
                    m.created_at,
                    m.expiration_date,
                    m.status,
                    m.payment_status,
                    m.notification_sent,
                    m.organization_id,
                    m.location_id,
                    l.name as location_name,
                    o.name as organization_name
                FROM members m
                LEFT JOIN locations l ON m.location_id = l.id
                LEFT JOIN organizations o ON m.organization_id = o.id
                WHERE m.organization_id = ?
                ORDER BY m.created_at DESC
            ''', (organization_id,))

            return cursor.fetchall()

    except Exception as e:
        raise Exception(f"Error fetching members: {e}")

def get_payments_by_organization(organization_id):
    """Get all payments for a specific organization"""
    try:
        with sqlite3.connect(DATABASE, timeout=20.0) as conn:
            cursor = conn.cursor()

            cursor.execute('''
                SELECT
                    p.id,
                    p.membership_id,
                    p.amount,
                    p.original_amount,
                    p.discount_amount,
                    p.date,
                    p.notes,
                    p.payment_type,
                    p.discount_code,
                    p.organization_id,
                    m.name as member_name,
                    o.name as organization_name
                FROM payments p
                LEFT JOIN members m ON p.membership_id = m.membership_id AND p.organization_id = m.organization_id
                LEFT JOIN organizations o ON p.organization_id = o.id
                WHERE p.organization_id = ?
                ORDER BY p.date DESC
            ''', (organization_id,))

            return cursor.fetchall()

    except Exception as e:
        raise Exception(f"Error fetching payments: {e}")

def calculate_expiration_date(membership_type):
    """Calculate expiration date based on membership type"""
    today = datetime.now()
    return (today + timedelta(days=365)).strftime('%Y-%m-%d')  # Default 1 year

def send_email_notification(email, subject, message):
    """Send email notification"""
    try:
        print(f"DEBUG: Attempting to send email to: {email}")
        print(f"DEBUG: Email configuration - Server: {SMTP_SERVER}, Port: {SMTP_PORT}")
        print(f"DEBUG: Email address: {EMAIL_ADDRESS}")
        print(f"DEBUG: Email password length: {len(EMAIL_PASSWORD) if EMAIL_PASSWORD else 0}")
        
        msg = MIMEMultipart()
        msg['From'] = EMAIL_ADDRESS
        msg['To'] = email
        msg['Subject'] = subject

        msg.attach(MIMEText(message, 'html'))

        print(f"DEBUG: Connecting to SMTP server...")
        server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT)
        server.set_debuglevel(1)  # Enable SMTP debugging
        print(f"DEBUG: Starting TLS...")
        server.starttls()
        print(f"DEBUG: Logging in to email server...")
        server.login(EMAIL_ADDRESS, EMAIL_PASSWORD)
        print(f"DEBUG: Sending email...")
        server.send_message(msg)
        print(f"DEBUG: Email sent successfully!")
        server.quit()
        return True
    except Exception as e:
        print(f"DEBUG: Email error details: {type(e).__name__}: {str(e)}")
        print(f"DEBUG: Full error traceback:")
        import traceback
        traceback.print_exc()
        return False

def send_sms_notification(phone, message):
    """Send SMS notification via Twilio"""
    try:
        client = Client(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)
        message = client.messages.create(
            body=message,
            from_=TWILIO_PHONE_NUMBER,
            to=phone
        )
        return True
    except Exception as e:
        print(f"SMS error: {e}")
        return False

def format_cameroon_phone(phone):
    """Format phone number for Cameroon"""
    return phone.strip()

def validate_phone_number(phone):
    """Validate Cameroon phone number format"""
    if not phone:
        return False
    
    phone_digits = re.sub(r'\D', '', phone)
    
    if phone_digits.startswith('237'):
        return len(phone_digits) == 12 and phone_digits[3:4] in ['6', '2']
    elif phone_digits.startswith('6') or phone_digits.startswith('2'):
        return len(phone_digits) == 9
    
    return False

# ============================================================================
# SETTINGS FUNCTIONS
# ============================================================================

def get_setting(key, default_value=None, organization_id=None):
    """Get a setting value from the database"""
    try:
        with sqlite3.connect(DATABASE, timeout=10.0) as conn:
            cursor = conn.cursor()
            
            if organization_id:
                cursor.execute('SELECT setting_value FROM settings WHERE setting_key = ? AND organization_id = ?', 
                             (key, organization_id))
            else:
                cursor.execute('SELECT setting_value FROM global_settings WHERE setting_key = ?', (key,))
            
            result = cursor.fetchone()
            return result[0] if result else default_value
    except sqlite3.Error as e:
        print(f"Error getting setting {key}: {e}")
        return default_value

def update_setting(key, value, organization_id=None):
    """Update a setting value in the database"""
    try:
        with sqlite3.connect(DATABASE, timeout=10.0) as conn:
            cursor = conn.cursor()
            
            if organization_id:
                cursor.execute('''
                    INSERT OR REPLACE INTO settings (setting_key, setting_value, organization_id, updated_at)
                    VALUES (?, ?, ?, datetime('now'))
                ''', (key, value, organization_id))
            else:
                cursor.execute('''
                    INSERT OR REPLACE INTO global_settings (setting_key, setting_value, updated_at)
                    VALUES (?, ?, datetime('now'))
                ''', (key, value))
            
            conn.commit()
            return True
    except sqlite3.Error as e:
        print(f"Error updating setting {key}: {e}")
        return False

def get_currency_symbol():
    """Get the current currency symbol"""
    return get_setting('currency_symbol', '$')

def get_currency_code():
    """Get the current currency code"""
    return get_setting('currency_code', 'USD')

def get_default_language():
    """Get the default language setting"""
    return get_setting('default_language', 'en')

def fix_database_schema():
    """Fix missing columns in existing database - only if tables exist"""
    try:
        with sqlite3.connect(DATABASE, timeout=20.0) as conn:
            cursor = conn.cursor()

            print("🔧 Checking and fixing database schema...")

            # First check if any tables exist at all
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
            existing_tables = [row[0] for row in cursor.fetchall()]

            if not existing_tables:
                print("ℹ️  No tables found. Will run full initialization...")
                return True  # Let init_db() handle everything

            print(f"Found existing tables: {existing_tables}")

            # Only fix members table if it exists - ADD PHOTO COLUMN
            if 'members' in existing_tables:
                cursor.execute("PRAGMA table_info(members)")
                member_columns = [column[1] for column in cursor.fetchall()]

                if 'photo_filename' not in member_columns:
                    print("Adding 'photo_filename' column to members table...")
                    cursor.execute('ALTER TABLE members ADD COLUMN photo_filename TEXT')

            # ... rest of existing fix_database_schema code ...

            conn.commit()
            print("✅ Database schema updated successfully!")
            return True

    except Exception as e:
        print(f"❌ Error fixing database schema: {e}")
        return False

# ============================================================================
# BABEL/LANGUAGE CONFIGURATION
# ============================================================================

babel = Babel()
babel.init_app(app)

LANGUAGES = {
    'en': 'English',
    'fr': 'Français', 
    'es': 'Español'
}

def get_current_locale():
    """Get current locale without causing recursion"""
    if request.args.get('lang'):
        session['language'] = request.args.get('lang')
    
    if 'language' in session and session['language'] in LANGUAGES:
        return session['language']
    
    return request.accept_languages.best_match(LANGUAGES.keys()) or 'en'


@app.context_processor
def inject_currency():
    """Make currency symbol and code available in all templates with proper updates"""
    org_name = None
    currency_symbol = '$'  # Default fallback
    currency_code = 'USD'  # Default fallback
    current_lang = 'en'    # Default fallback
    
    try:
        # Get organization info if user is logged in
        if 'organization_id' in session and 'user_id' in session:
            db = get_db()
            cursor = db.cursor()
            
            org_id = session['organization_id']
            
            # Get organization name
            cursor.execute("SELECT name FROM organizations WHERE id = ?", (org_id,))
            result = cursor.fetchone()
            if result:
                org_name = result[0] if isinstance(result, tuple) else result["name"]
            
            # Get currency settings for this organization
            currency_symbol = get_setting('currency_symbol', '$', org_id) or '$'
            currency_code = get_setting('currency_code', 'USD', org_id) or 'USD'
            current_lang = get_setting('default_language', 'en', org_id) or 'en'
            
            # Update session with current language if it's different
            if session.get('language') != current_lang:
                session['language'] = current_lang
        
        # Use session language if available
        if 'language' in session:
            current_lang = session['language']
        
        # Ensure current language is valid
        if current_lang not in LANGUAGES:
            current_lang = 'en'

        return {
            'LANGUAGES': LANGUAGES,
            'CURRENT_LANGUAGE': current_lang,
            'currency_symbol': currency_symbol,
            'currency_code': currency_code,
            'organization_name': org_name,
            'is_global_superadmin': is_global_superadmin(),
            'is_org_superadmin': is_org_superadmin()
        }

    except Exception as e:
        print(f"Error in context processor: {e}")
        # Return safe defaults on error
        return {
            'LANGUAGES': LANGUAGES,
            'CURRENT_LANGUAGE': 'en',
            'currency_symbol': '$',
            'currency_code': 'USD',
            'organization_name': None,
            'is_global_superadmin': False,
            'is_org_superadmin': False
        }

# Enhanced currency functions that refresh from database
def get_currency_symbol(force_refresh=False):
    """Get the current currency symbol with optional force refresh"""
    try:
        if 'organization_id' in session:
            org_id = session['organization_id']
            return get_setting('currency_symbol', '$', org_id) or '$'
        return '$'
    except Exception:
        return '$'

def get_currency_code(force_refresh=False):
    """Get the current currency code with optional force refresh"""
    try:
        if 'organization_id' in session:
            org_id = session['organization_id']
            return get_setting('currency_code', 'USD', org_id) or 'USD'
        return 'USD'
    except Exception:
        return 'USD'

def get_default_language(force_refresh=False):
    """Get the default language setting with optional force refresh"""
    try:
        if 'organization_id' in session:
            org_id = session['organization_id']
            return get_setting('default_language', 'en', org_id) or 'en'
        return 'en'
    except Exception:
        return 'en'

# ============================================================================
# DISCOUNT VALIDATION FUNCTIONS
# ============================================================================

def validate_discount_code(code, amount, membership_id=None):
    """Validate discount code and return discount info"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        org_id = session.get('organization_id')
        cursor.execute('''
            SELECT id, code, discount_type, discount_value, min_amount, 
                   max_uses, current_uses, start_date, end_date, status
            FROM discounts 
            WHERE code = ? AND organization_id = ? AND status = 'active'
        ''', (code.upper(), org_id))
        
        discount = cursor.fetchone()
        
        if not discount:
            return None, "Invalid or inactive discount code"
        
        discount_id, code, discount_type, discount_value, min_amount, max_uses, current_uses, start_date, end_date, status = discount
        
        # Check date validity
        today = datetime.now().date()
        if start_date:
            start = datetime.strptime(start_date, '%Y-%m-%d').date()
            if today < start:
                return None, "Discount code not yet active"
        
        if end_date:
            end = datetime.strptime(end_date, '%Y-%m-%d').date()
            if today > end:
                return None, "Discount code has expired"
        
        # Check usage limits
        if max_uses and current_uses >= max_uses:
            return None, "Discount code usage limit reached"
        
        # Check minimum amount
        if amount < min_amount:
            return None, f"Minimum amount of {get_currency_symbol()}{min_amount} required"
        
        # Check if user already used this discount
        if membership_id:
            cursor.execute('''
                SELECT COUNT(*) FROM discount_usage 
                WHERE discount_id = ? AND membership_id = ? AND organization_id = ?
            ''', (discount_id, membership_id, org_id))
            if cursor.fetchone()[0] > 0:
                return None, "You have already used this discount code"
        
        # Calculate discount amount
        if discount_type == 'percentage':
            discount_amount = amount * (discount_value / 100)
        else:  # fixed
            discount_amount = discount_value
        
        discount_amount = min(discount_amount, amount)
        
        return {
            'id': discount_id,
            'code': code,
            'type': discount_type,
            'value': discount_value,
            'amount': discount_amount,
            'final_amount': amount - discount_amount
        }, None
        
    except Exception as e:
        return None, f"Error validating discount: {e}"

def apply_discount(discount_id, membership_id, amount_saved):
    """Apply discount and update usage"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        org_id = session.get('organization_id')
        
        cursor.execute('''
            INSERT INTO discount_usage (discount_id, membership_id, amount_saved, organization_id)
            VALUES (?, ?, ?, ?)
        ''', (discount_id, membership_id, amount_saved, org_id))
        
        cursor.execute('''
            UPDATE discounts 
            SET current_uses = current_uses + 1 
            WHERE id = ?
        ''', (discount_id,))
        
        db.commit()
        return True
    except Exception as e:
        print(f"Error applying discount: {e}")
        return False

# ============================================================================
# ROUTES - AUTHENTICATION
# =======================================================================

@app.route('/login', methods=['GET', 'POST'])
def login():
    """Enhanced login route with comprehensive error handling"""
    if request.method == 'POST':
        try:
            username = request.form.get('username', '').strip()
            password = request.form.get('password', '')

            print(f"🔐 Login attempt for username: {username}")

            if not username or not password:
                flash('❌ Username and password are required.', 'danger')
                return render_template('login.html')

            # Use safe login query
            user_data = safe_login_query(username)

            if not user_data:
                print(f"❌ User not found: {username}")
                flash('❌ Invalid username or password.', 'danger')
                return render_template('login.html')

            # Convert to dict for easier access
            user = {
                'id': user_data[0],
                'username': user_data[1],
                'email': user_data[2],
                'password_hash': user_data[3],
                'organization_id': user_data[4],
                'is_admin': user_data[5] if len(user_data) > 5 else 0,
                'is_superadmin': user_data[6] if len(user_data) > 6 else 0,
                'is_global_superadmin': user_data[7] if len(user_data) > 7 else 0,
                'org_name': user_data[8] if len(user_data) > 8 else 'Unknown',
                'org_status': user_data[9] if len(user_data) > 9 else 'active'
            }

            print(f"✅ User found: {user['username']}, Admin: {user['is_admin']}, SuperAdmin: {user['is_superadmin']}, Global: {user['is_global_superadmin']}")

            # Verify password
            if not check_password_hash(user['password_hash'], password):
                print(f"❌ Invalid password for user: {username}")
                flash('❌ Invalid username or password.', 'danger')
                return render_template('login.html')

            # Check organization status (except for global superadmin)
            if not user['is_global_superadmin'] and user['org_status'] != 'active':
                flash('❌ Your organization is currently inactive. Please contact support.', 'danger')
                return render_template('login.html')

            # Clear and set session
            session.clear()
            session['user_id'] = user['id']
            session['username'] = user['username']
            session['email'] = user['email'] or ''
            session['organization_id'] = user['organization_id']
            session['organization_name'] = user['org_name'] or 'Unknown'
            session['is_admin'] = bool(user['is_admin'])
            session['is_superadmin'] = bool(user['is_superadmin'])
            session['is_global_superadmin'] = bool(user['is_global_superadmin'])
            session['admin'] = True  # Legacy compatibility

            print(f"✅ Session created for {username}")
            print(f"   Organization: {session.get('organization_name')}")
            print(f"   Permissions: Admin={session.get('is_admin')}, Super={session.get('is_superadmin')}, Global={session.get('is_global_superadmin')}")

            flash(f'✅ Welcome back, {username}!', 'success')

            if session['is_global_superadmin']:
                flash('🌟 Global Superadmin access granted.', 'info')
            elif session['is_superadmin']:
                flash(f'🏢 Organization Admin access for {session.get("organization_name", "Unknown")}.', 'info')

            return redirect(url_for('dashboard'))

        except Exception as e:
            print(f"❌ Unexpected error during login: {e}")
            flash('❌ Login error. Please try again.', 'danger')

    return render_template('login.html')

@app.route('/signup', methods=['GET', 'POST'])
def signup():
    """Regular organization admin signup"""
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '')
        org_name = request.form.get('org_name', '').strip()
        industry = request.form.get('industry', '').strip()
        location = request.form.get('location', '').strip()
        
        # Validation
        errors = []
        if not all([username, email, password, org_name, location]):
            errors.append('All fields except industry are required')
        if len(username) < 3:
            errors.append('Username must be at least 3 characters long')
        if len(password) < 6:
            errors.append('Password must be at least 6 characters long')
        if '@' not in email:
            errors.append('Please enter a valid email address')
            
        if errors:
            for error in errors:
                flash(f'❌ {error}', 'danger')
            return render_template('signup.html')
        
        try:
            db = get_db()
            cursor = db.cursor()
            
            # Check if username already exists
            cursor.execute('SELECT id FROM users WHERE LOWER(username) = LOWER(?)', (username,))
            if cursor.fetchone():
                flash('❌ Username already exists. Please choose a different one.', 'danger')
                return render_template('signup.html')
            
            # Check if email already exists
            cursor.execute('SELECT id FROM users WHERE LOWER(email) = LOWER(?)', (email,))
            if cursor.fetchone():
                flash('❌ Email already registered. Please use a different email.', 'danger')
                return render_template('signup.html')
            
            # Handle organization
            cursor.execute('SELECT id FROM organizations WHERE LOWER(name) = LOWER(?)', (org_name,))
            org = cursor.fetchone()
            
            if not org:
                cursor.execute(
                    'INSERT INTO organizations (name, industry, location, status) VALUES (?, ?, ?, ?)',
                    (org_name, industry, location, 'active')
                )
                org_id = cursor.lastrowid
            else:
                org_id = org[0]
            
            # Create user
            password_hash = generate_password_hash(password, method='pbkdf2:sha256')
            
            cursor.execute('''
                INSERT INTO users (username, email, password_hash, organization_id, 
                                 is_admin, is_superadmin, is_global_superadmin)
                VALUES (?, ?, ?, ?, 1, 1, 0)
            ''', (username, email, password_hash, org_id))
            
            db.commit()
            flash('✅ Organization admin account created successfully! You can now log in.', 'success')
            return redirect(url_for('login'))
            
        except sqlite3.IntegrityError as e:
            db.rollback()
            flash('❌ Account creation failed. Please try again.', 'danger')
            print(f"Database error: {e}")
        except Exception as e:
            db.rollback()
            flash('❌ An unexpected error occurred during signup', 'danger')
            print(f"Error: {e}")
    
    return render_template('signup.html')

@app.route('/admin/signup', methods=['GET', 'POST'])
def admin_signup():
    """Global admin signup with secret key"""
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')
        organization_id = request.form.get('organization_id')
        is_global_superadmin = bool(request.form.get('is_global_superadmin'))
        secret_key = request.form.get('secret_key', '')
        
        # Validation
        errors = []
        if not all([username, email, password]):
            errors.append('Username, email, and password are required')
        if password != confirm_password:
            errors.append('Passwords do not match')
        if len(password) < 6:
            errors.append('Password must be at least 6 characters long')
        if '@' not in email:
            errors.append('Please enter a valid email address')
        
        if is_global_superadmin and secret_key != GLOBAL_ADMIN_SECRET:
            errors.append('Invalid secret key for global admin access')
        
        if not is_global_superadmin and not organization_id:
            errors.append('Organization is required for organization admins')
        
        if errors:
            for error in errors:
                flash(f'❌ {error}', 'error')
        else:
            try:
                db = get_db()
                cursor = db.cursor()
                
                cursor.execute('SELECT id FROM users WHERE LOWER(username) = LOWER(?)', (username,))
                if cursor.fetchone():
                    flash('❌ Username already exists. Please choose a different one.', 'error')
                else:
                    cursor.execute('SELECT id FROM users WHERE LOWER(email) = LOWER(?)', (email,))
                    if cursor.fetchone():
                        flash('❌ Email already registered. Please use a different email.', 'error')
                    else:
                        password_hash = generate_password_hash(password, method='pbkdf2:sha256')
                        org_id = None if is_global_superadmin else organization_id
                        
                        cursor.execute('''
                            INSERT INTO users (username, email, password_hash, organization_id, 
                                             is_admin, is_superadmin, is_global_superadmin)
                            VALUES (?, ?, ?, ?, ?, ?, ?)
                        ''', (username, email, password_hash, org_id, 1, 
                              1 if is_global_superadmin else 1, 
                              1 if is_global_superadmin else 0))
                        
                        db.commit()
                        
                        admin_type = "Global Superadmin" if is_global_superadmin else "Organization Admin"
                        flash(f'✅ {admin_type} account created successfully! You can now log in.', 'success')
                        return redirect(url_for('login'))
                        
            except sqlite3.IntegrityError as e:
                db.rollback()
                flash('❌ Error creating account. Please try again.', 'error')
                print(f"Database error: {e}")
            except Exception as e:
                db.rollback()
                flash('❌ An unexpected error occurred', 'error')
                print(f"Error: {e}")
    
    # Get organizations for dropdown
    try:
        db = get_db()
        cursor = db.cursor()
        cursor.execute('SELECT id, name FROM organizations WHERE status = ? ORDER BY name', ('active',))
        organizations = cursor.fetchall()
    except:
        organizations = []
    
    return render_template('admin_signup.html', organizations=organizations)

@app.route('/logout')
def logout():
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for('login'))

# ============================================================================
# ROUTES - DASHBOARD AND MAIN PAGES
# ============================================================================

@app.route('/')
def index():
    if 'user_id' in session:
        return redirect(url_for('dashboard'))
    return redirect(url_for('login'))

@app.route('/dashboard')
@require_login
def dashboard():
    """Enhanced dashboard with comprehensive analytics, organization filtering, and check-in statistics"""
    try:
        db = get_db()
        cursor = db.cursor()

        accessible_orgs = get_accessible_organizations()
        selected_org_id = request.args.get('org_id', type=int)

        # Organization filter logic
        if is_global_superadmin():
            if selected_org_id:
                org_filter = "WHERE m.organization_id = ?"
                org_params = (selected_org_id,)
                current_org_id = selected_org_id
            else:
                org_filter = ""
                org_params = ()
                current_org_id = None
        else:
            current_org_id = get_user_organization_id()
            org_filter = "WHERE m.organization_id = ?"
            org_params = (current_org_id,)

        # Get comprehensive member statistics
        cursor.execute(f'''
            SELECT
                COUNT(*) as total_members,
                COUNT(CASE WHEN m.status = 'active' THEN 1 END) as active_members,
                COUNT(CASE WHEN m.status = 'expired' THEN 1 END) as expired_members,
                COUNT(CASE WHEN m.payment_status = 'Paid' THEN 1 END) as paid_members,
                COUNT(CASE WHEN m.payment_status = 'Unpaid' THEN 1 END) as unpaid_members
            FROM members m
            {org_filter}
        ''', org_params)
        stats = cursor.fetchone()

        # Get total payments
        payment_org_filter = org_filter.replace('m.', 'p.') if org_filter else ""
        cursor.execute(f'''
            SELECT COALESCE(SUM(amount), 0) as total_payments
            FROM payments p
            {payment_org_filter}
        ''', org_params)
        total_payments = cursor.fetchone()['total_payments']

        # Get prepaid analytics
        prepaid_org_filter = org_filter.replace('m.', 'pb.') if org_filter else ""
        if current_org_id:
            prepaid_analytics = get_prepaid_analytics(current_org_id)
        else:
            # Global view - sum all organizations
            cursor.execute('''
                SELECT
                    COALESCE(SUM(current_balance), 0) AS total_balance,
                    COALESCE(SUM(total_recharged), 0) AS total_recharged,
                    COALESCE(SUM(total_spent), 0) AS total_spent,
                    COALESCE(SUM(total_bonus_earned), 0) AS total_bonus,
                    COUNT(*) AS active_cards
                FROM prepaid_balances
                WHERE current_balance > 0
            ''')
            prepaid_result = cursor.fetchone()
            prepaid_analytics = {
                'total_balance': prepaid_result[0] if prepaid_result else 0,
                'total_recharged': prepaid_result[1] if prepaid_result else 0,
                'total_spent': prepaid_result[2] if prepaid_result else 0,
                'total_bonus': prepaid_result[3] if prepaid_result else 0,
                'active_cards': prepaid_result[4] if prepaid_result else 0,
                'recent_transactions': 0
            }

        # Get check-in statistics for dashboard
        checkin_org_filter = org_filter.replace('m.', 'c.') if org_filter else ""
        cursor.execute(f'''
            SELECT
                COUNT(*) as todays_checkins,
                COUNT(CASE WHEN status = 'checked_in' THEN 1 END) as currently_checked_in,
                COUNT(DISTINCT membership_id) as unique_visitors_today
            FROM checkins c
            {checkin_org_filter}
            {'AND' if checkin_org_filter else 'WHERE'} date(c.checkin_time) = date('now')
        ''', org_params)
        checkin_stats = cursor.fetchone()

        # Get members expiring in next 7 days
        warning_date = (datetime.now() + timedelta(days=7)).strftime('%Y-%m-%d')
        cursor.execute(f'''
            SELECT COUNT(*) as expiring_soon
            FROM members m
            {org_filter}
            {'AND' if org_filter else 'WHERE'} m.expiration_date <= ? AND m.status = 'active'
        ''', org_params + (warning_date,))
        expiring_soon = cursor.fetchone()['expiring_soon']

        # Get recent members
        cursor.execute(f'''
            SELECT m.membership_id, m.name, m.membership_type, m.expiration_date, m.status, o.name as org_name
            FROM members m
            JOIN organizations o ON m.organization_id = o.id
            {org_filter}
            ORDER BY m.created_at DESC
            LIMIT 5
        ''', org_params)
        recent_members = cursor.fetchall()

        # Get recent payments
        cursor.execute(f'''
            SELECT p.*, m.name, o.name as org_name
            FROM payments p
            JOIN members m ON p.membership_id = m.membership_id AND p.organization_id = m.organization_id
            JOIN organizations o ON p.organization_id = o.id
            {payment_org_filter}
            ORDER BY p.date DESC
            LIMIT 10
        ''', org_params)
        recent_payments = cursor.fetchall()

        # Get recent prepaid transactions
        cursor.execute(f'''
            SELECT pt.*, m.name
            FROM prepaid_transactions pt
            JOIN members m ON pt.membership_id = m.membership_id AND pt.organization_id = m.organization_id
            {prepaid_org_filter.replace('pb.', 'pt.')}
            ORDER BY pt.transaction_date DESC
            LIMIT 5
        ''', org_params)
        recent_prepaid_transactions = cursor.fetchall()

        # Get expiring memberships (next 30 days)
        cursor.execute(f'''
            SELECT m.*, o.name as org_name
            FROM members m
            JOIN organizations o ON m.organization_id = o.id
            {org_filter}
            {'AND' if org_filter else 'WHERE'} m.expiration_date BETWEEN date('now') AND date('now', '+30 days')
            AND m.status = 'active'
            ORDER BY m.expiration_date ASC
            LIMIT 10
        ''', org_params)
        expiring_memberships = cursor.fetchall()

        # Chart data for member registrations
        cursor.execute(f'''
            SELECT strftime('%Y-%m', m.created_at) as month, COUNT(*)
            FROM members m
            {org_filter}
            GROUP BY month
            ORDER BY month
        ''', org_params)
        member_chart_data = cursor.fetchall()

        member_chart_labels = [row[0] for row in member_chart_data] if member_chart_data else []
        member_chart_values = [row[1] for row in member_chart_data] if member_chart_data else []

        # Chart data for payments
        cursor.execute(f'''
            SELECT strftime('%Y-%m', p.date) as month, SUM(p.amount)
            FROM payments p
            {payment_org_filter}
            {'AND' if payment_org_filter else 'WHERE'} p.date IS NOT NULL
            GROUP BY month
            ORDER BY month
        ''', org_params)
        payment_chart_data = cursor.fetchall()

        payment_chart_labels = [row[0] for row in payment_chart_data] if payment_chart_data else []
        payment_chart_values = [row[1] for row in payment_chart_data] if payment_chart_data else []

        return render_template('dashboard.html',
            stats=stats,
            recent_payments=recent_payments,
            recent_prepaid_transactions=recent_prepaid_transactions,
            prepaid_analytics=prepaid_analytics,
            checkin_stats=checkin_stats,
            expiring_memberships=expiring_memberships,
            accessible_orgs=accessible_orgs,
            selected_org_id=selected_org_id,
            is_global_superadmin=is_global_superadmin(),
            is_org_superadmin=is_org_superadmin(),
            total_members=stats['total_members'],
            active_members=stats['active_members'],
            expired_members=stats['expired_members'],
            paid_members=stats['paid_members'],
            unpaid_members=stats['unpaid_members'],
            total_payments=total_payments,
            expiring_soon=expiring_soon,
            recent_members=recent_members,
            member_chart_labels=member_chart_labels,
            member_chart_values=member_chart_values,
            payment_chart_labels=payment_chart_labels,
            payment_chart_values=payment_chart_values
        )

    except sqlite3.Error as e:
        flash(f"Dashboard error: {e}", "danger")
        return render_template(
            "dashboard.html",
            **default_dashboard_data()
        )



@app.route('/register', methods=['GET', 'POST'])
@require_login
def register():
    """Register member with optional initial prepaid balance and robust error handling"""
    if request.method == 'POST':
        # Input validation
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip()
        phone = request.form.get('phone', '').strip()
        membership_type = request.form.get('membership_type', '').strip()
        photo = request.files.get('photo')
        initial_prepaid = request.form.get('initial_prepaid', '0').strip()

        # Validate required fields
        if not name or not phone or not membership_type:
            flash("Name, phone, and membership type are required.", "danger")
            return render_template('register.html')

        # Validate email format if provided
        if email and not re.match(r'^[^@]+@[^@]+\.[^@]+$', email):
            flash("Invalid email format.", "danger")
            return render_template('register.html')

        # Validate phone format
        if not re.match(r'^\+?[\d\s\-\(\)]+$', phone):
            flash("Invalid phone format.", "danger")
            return render_template('register.html')

        # Validate prepaid amount
        try:
            initial_prepaid_amount = float(initial_prepaid) if initial_prepaid else 0.0
            if initial_prepaid_amount < 0:
                flash("Prepaid amount cannot be negative.", "danger")
                return render_template('register.html')
        except ValueError:
            flash("Invalid prepaid amount format.", "danger")
            return render_template('register.html')

        try:
            db = get_db()
            cursor = db.cursor()
            org_id = session.get('organization_id', 1)

            # Generate unique membership ID with retry mechanism
            max_retries = 5
            membership_id = None
            photo_filename = None

            for attempt in range(max_retries):
                try:
                    # Get next available number using atomic operation
                    cursor.execute("""
                        SELECT COALESCE(MAX(CAST(SUBSTR(membership_id, 5) AS INTEGER)), 0) + 1
                        FROM members
                        WHERE membership_id LIKE 'MBR-%' AND organization_id = ?
                    """, (org_id,))

                    next_number = cursor.fetchone()[0]
                    membership_id = f"MBR-{next_number:04d}"

                    # Set initial status as pending - will be updated to active after payment
                    status = 'Pending'

                    # Process photo upload BEFORE database insert
                    photo_error = False
                    if photo and photo.filename:
                        try:
                            photo_filename = process_and_save_photo(photo, membership_id)
                            if not photo_filename:
                                photo_error = True
                        except Exception as photo_err:
                            app.logger.error(f"Photo processing error: {photo_err}")
                            photo_error = True

                    # Insert the new member with the generated ID and pending status
                    cursor.execute('''
                        INSERT INTO members (membership_id, name, email, phone, membership_type, 
                                          organization_id, photo_filename, status, payment_status)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 'Unpaid')
                    ''', (membership_id, name, email, phone, membership_type, org_id, photo_filename))

                    # If we get here, the insert succeeded
                    break

                except sqlite3.IntegrityError as ie:
                    if "UNIQUE constraint failed" in str(ie) and attempt < max_retries - 1:
                        # Delete the photo file if it was created but insert failed
                        if photo_filename:
                            try:
                                delete_member_photo(membership_id)
                            except:
                                pass
                        # Retry with next number
                        continue
                    else:
                        raise ie
            else:
                # All retries failed
                flash("Unable to generate unique membership ID. Please try again.", "danger")
                return render_template('register.html')

            # Generate QR code
            qr_error = False
            try:
                qr_data = membership_id
                qr_img = qrcode.make(qr_data)

                # Ensure QR codes directory exists
                qr_dir = 'static/qr_codes'
                os.makedirs(qr_dir, exist_ok=True)

                qr_path = f'{qr_dir}/{membership_id}.png'
                qr_img.save(qr_path)
            except Exception as qr_err:
                app.logger.error(f"QR code generation error: {qr_err}")
                qr_error = True

            # Add initial prepaid balance if specified
            prepaid_result = None
            prepaid_error = False
            if initial_prepaid_amount > 0:
                try:
                    admin_user_id = session.get('user_id')
                    success, result = recharge_prepaid_card(
                        membership_id,
                        org_id,
                        initial_prepaid_amount,
                        admin_user_id,
                        "Initial prepaid balance"
                    )
                    if success:
                        prepaid_result = result
                    else:
                        prepaid_error = True
                        app.logger.error(f"Prepaid recharge failed: {result}")
                except Exception as prepaid_err:
                    app.logger.error(f"Prepaid processing error: {prepaid_err}")
                    prepaid_error = True

            # Commit the transaction
            db.commit()

            # Send welcome email
            email_error = False
            if email:
                print(f"DEBUG: Email provided for member: {email}")
                try:
                    # Calculate expiration date for email
                    expiration_date = calculate_expiration_date(membership_type)
                    print(f"DEBUG: Calculated expiration date: {expiration_date}")
                    
                    if prepaid_result and initial_prepaid_amount > 0:
                        # Send email with prepaid info
                        print(f"DEBUG: Sending welcome email with prepaid info")
                        send_welcome_email_with_prepaid(
                            membership_id, name, email, membership_type,
                            expiration_date, initial_prepaid_amount, prepaid_result
                        )
                    else:
                        # Send standard welcome email
                        print(f"DEBUG: Sending standard welcome email")
                        welcome_subject = f"🎉 Welcome to MemberSync! - {membership_id}"
                        exp_date = datetime.strptime(expiration_date, '%Y-%m-%d').strftime('%B %d, %Y')

                        welcome_message = f"""
                        <html>
                        <body>
                            <h2>Welcome to MemberSync!</h2>
                            <p>Dear {name},</p>
                            <p>Thank you for registering with us! Your membership details:</p>
                            <ul>
                                <li><strong>Membership ID:</strong> {membership_id}</li>
                                <li><strong>Membership Type:</strong> {membership_type}</li>
                                <li><strong>Expiration Date:</strong> {exp_date}</li>
                            </ul>
                            <p>Please keep your membership ID for future reference.</p>
                            <p>Best regards,<br>The MemberSync Team</p>
                        </body>
                        </html>
                        """

                        email_sent = send_email_notification(email, welcome_subject, welcome_message)
                        print(f"DEBUG: Email sending result: {email_sent}")
                        if not email_sent:
                            email_error = True
                            print(f"DEBUG: Email sending failed, setting email_error to True")
                except Exception as email_err:
                    print(f"DEBUG: Exception in email sending: {email_err}")
                    app.logger.error(f"Email sending error: {email_err}")
                    email_error = True
            else:
                print(f"DEBUG: No email provided for member, skipping email sending")

            # Build success message with warnings
            success_msg = f"Member registered successfully! Membership ID: {membership_id}"
            warnings = []

            if prepaid_result and initial_prepaid_amount > 0:
                success_msg += f" with initial prepaid balance of {get_currency_symbol()}{prepaid_result['new_balance']:.2f}"
                if prepaid_result.get('bonus_amount', 0) > 0:
                    success_msg += f" (including {get_currency_symbol()}{prepaid_result['bonus_amount']:.2f} bonus)"
                success_msg += "!"

            if prepaid_error:
                warnings.append("Failed to add prepaid balance")
            if photo_error:
                warnings.append("Error processing photo")
            if qr_error:
                warnings.append("QR code could not be generated")
            if email_error:
                warnings.append("Welcome email could not be sent")

            if warnings:
                flash(f"{success_msg} However, some issues occurred: {', '.join(warnings)}.", "warning")
            else:
                flash(success_msg, "success")

            # Redirect based on whether prepaid was used
            if initial_prepaid_amount > 0:
                return redirect(url_for('prepaid_card_management', membership_id=membership_id))
            else:
                return redirect(url_for('payments', membership_id=membership_id))

        except sqlite3.Error as e:
            app.logger.error(f"Database error during registration: {e}")
            flash(f"Database error: {str(e)}", "danger")
            return render_template('register.html')
        except Exception as e:
            app.logger.error(f"Unexpected error during registration: {e}")
            flash("An unexpected error occurred. Please try again.", "danger")
            return render_template('register.html')

    return render_template('register.html')

# Add this missing function for sending welcome email with prepaid info
def send_welcome_email_with_prepaid(membership_id, name, email, membership_type, expiration_date, initial_amount, prepaid_result):
    """Send welcome email with prepaid card information"""
    try:
        currency = get_currency_symbol()
        exp_date = datetime.strptime(expiration_date, '%Y-%m-%d').strftime('%B %d, %Y')

        html_content = f"""
        <html>
        <body style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto;">
            <div style="background: linear-gradient(135deg, #28a745 0%, #20c997 100%); color: white; padding: 20px; text-align: center;">
                <h2>🎉 Welcome to MemberSync!</h2>
            </div>
            <div style="padding: 20px; background: #f8f9fa;">
                <h3>Hello {name}!</h3>
                <p>Thank you for registering with us! Your membership details:</p>

                <div style="background: white; padding: 15px; border-radius: 5px; margin: 20px 0;">
                    <h4>Membership Information:</h4>
                    <ul>
                        <li><strong>Membership ID:</strong> {membership_id}</li>
                        <li><strong>Membership Type:</strong> {membership_type}</li>
                        <li><strong>Expiration Date:</strong> {exp_date}</li>
                    </ul>
                </div>

                <div style="background: white; padding: 15px; border-radius: 5px; margin: 20px 0; border-left: 4px solid #28a745;">
                    <h4>💳 Your Prepaid Card:</h4>
                    <ul>
                        <li><strong>Initial Recharge:</strong> {currency}{initial_amount:.2f}</li>
                        <li><strong>Bonus Amount:</strong> {currency}{prepaid_result.get('bonus_amount', 0):.2f}</li>
                        <li><strong>Total Balance:</strong> {currency}{prepaid_result['new_balance']:.2f}</li>
                    </ul>
                    <p>You can use your prepaid balance for services and payments!</p>
                </div>

                <p>Please keep your membership ID for future reference.</p>
                <p>Best regards,<br>The MemberSync Team</p>
            </div>
        </body>
        </html>
        """

        return send_email_notification(email, f"🎉 Welcome to MemberSync! - {membership_id}", html_content)

    except Exception as e:
        print(f"Error sending welcome email with prepaid info: {e}")
        return False




# ============================================================================
# ROUTES - MEMBER MANAGEMENT
# ============================================================================

@app.route('/members')
@require_login
def members():
    """View members with organization filtering and search"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        is_superadmin = is_global_superadmin()
        
        search = request.args.get('search', '')
        status_filter = request.args.get('status', '')
        
        query = '''
            SELECT m.membership_id, m.name, m.email, m.phone, 
                   m.membership_type, m.expiration_date, m.status, 
                   m.organization_id, m.created_at,
                   o.name as organization_name, 
                   l.name as location_name
            FROM members m 
            JOIN organizations o ON m.organization_id = o.id 
            LEFT JOIN locations l ON m.location_id = l.id
        '''
        
        params = []
        conditions = []
        
        if is_superadmin:
            org_filter_id = request.args.get('organization')
            if org_filter_id and org_filter_id != 'all':
                conditions.append('m.organization_id = ?')
                params.append(org_filter_id)
        else:
            org_filter, org_params = get_members_query_filter()
            if org_filter:
                conditions.append(org_filter.replace('WHERE ', ''))
                params.extend(org_params)
            else:
                org_id = session.get('organization_id')
                if org_id:
                    conditions.append('m.organization_id = ?')
                    params.append(org_id)
                else:
                    flash("Organization not found. Please log in again.", "danger")
                    return redirect(url_for('login'))
        
        if search:
            conditions.append('(m.name LIKE ? OR m.email LIKE ? OR m.membership_id LIKE ?)')
            search_param = f'%{search}%'
            params.extend([search_param, search_param, search_param])
        
        if status_filter and status_filter != 'all':
            conditions.append('m.status = ?')
            params.append(status_filter)
        
        if conditions:
            query += ' WHERE ' + ' AND '.join(conditions)
        
        query += ' ORDER BY m.created_at DESC'
        
        cursor.execute(query, params)
        members = cursor.fetchall()
        
        if is_superadmin:
            cursor.execute('SELECT id, name FROM organizations ORDER BY name')
            accessible_orgs = cursor.fetchall()
        else:
            accessible_orgs = get_accessible_organizations()
        
        return render_template('members.html', 
                             members=members,
                             accessible_orgs=accessible_orgs,
                             search_query=search,
                             status_filter=status_filter,
                             is_global_superadmin=is_superadmin,
                             selected_org=request.args.get('organization', 'all'))
        
    except sqlite3.Error as e:
        flash(f"Database error: {e}", "danger")
        return render_template('members.html', 
                             members=[],
                             accessible_orgs=[],
                             search_query='',
                             status_filter='',
                             is_global_superadmin=False,
                             selected_org='all')


@app.route('/member/<membership_id>')
@require_login
def member_profile(membership_id):
    """
    Display comprehensive member profile with check-in history,
    prepaid balance, and membership details.
    """
    try:
        # Check access first
        if not can_access_member(membership_id):
            flash('Access denied to this member.', 'danger')
            return redirect(url_for('members'))
        
        db = get_db()
        cursor = db.cursor()

        # Get member basic information with organization validation
        cursor.execute('''
            SELECT
                m.membership_id, m.name, m.email, m.phone, m.membership_type,
                m.expiration_date, m.status, m.created_at, m.photo_filename,
                m.organization_id, o.name as organization_name
            FROM members m
            JOIN organizations o ON m.organization_id = o.id
            WHERE m.membership_id = ?
        ''', (membership_id,))

        member = cursor.fetchone()

        if not member:
            flash("Member not found.", "danger")
            return redirect(url_for('members'))

        # Calculate membership expiration details safely
        days_until_expiry = None
        expiry_status = 'unknown'

        try:
            if member[5]:  # expiration_date exists and is not None
                exp_date = datetime.strptime(member[5], '%Y-%m-%d')
                today = datetime.now()
                # Calculate days as integer
                days_until_expiry = int((exp_date - today).days)

                if days_until_expiry < 0:
                    expiry_status = 'expired'
                elif days_until_expiry <= 7:
                    expiry_status = 'warning'
                else:
                    expiry_status = 'active'
            else:
                days_until_expiry = None
                expiry_status = 'no_expiry'
        except (ValueError, TypeError) as e:
            print(f"Error parsing expiration date for member {membership_id}: {e}")
            days_until_expiry = None
            expiry_status = 'invalid_date'

        # Get prepaid balance
        try:
            prepaid_balance = get_prepaid_balance(membership_id, org_id)
            if not prepaid_balance:
                prepaid_balance = {
                    'current_balance': 0.0,
                    'total_recharged': 0.0,
                    'total_spent': 0.0,
                    'total_bonus_earned': 0.0
                }
        except Exception as e:
            print(f"Error getting prepaid balance for member {membership_id}: {e}")
            prepaid_balance = {
                'current_balance': 0.0,
                'total_recharged': 0.0,
                'total_spent': 0.0,
                'total_bonus_earned': 0.0
            }

        # Get recent prepaid transactions
        try:
            cursor.execute('''
                SELECT
                    transaction_type, amount, balance_after, transaction_date
                FROM prepaid_transactions
                WHERE membership_id = ? AND organization_id = ?
                ORDER BY transaction_date DESC
                LIMIT 5
            ''', (membership_id, org_id))
            recent_prepaid_transactions = cursor.fetchall()
        except Exception as e:
            print(f"Error getting prepaid transactions for member {membership_id}: {e}")
            recent_prepaid_transactions = []

        # Get current check-in status
        try:
            current_checkin = is_member_checked_in(membership_id, org_id)
            if not current_checkin:
                current_checkin = {'is_checked_in': False}
        except Exception as e:
            print(f"Error getting check-in status for member {membership_id}: {e}")
            current_checkin = {'is_checked_in': False}

        # Get recent check-ins with duration calculation
        try:
            cursor.execute('''
                SELECT
                    checkin_time, checkout_time, service_type, status,
                    CASE
                        WHEN checkout_time IS NOT NULL THEN
                            ROUND((julianday(checkout_time) - julianday(checkin_time)) * 24, 1)
                        ELSE
                            ROUND((julianday('now') - julianday(checkin_time)) * 24, 1)
                    END as duration_hours
                FROM checkins
                WHERE membership_id = ? AND organization_id = ?
                ORDER BY checkin_time DESC
                LIMIT 5
            ''', (membership_id, org_id))
            recent_checkins = cursor.fetchall()
        except Exception as e:
            print(f"Error getting recent check-ins for member {membership_id}: {e}")
            recent_checkins = []

        # Get comprehensive check-in statistics
        try:
            cursor.execute('''
                SELECT
                    COUNT(*) as total_visits,
                    COUNT(CASE
                        WHEN date(checkin_time) >= date('now', '-30 days')
                        THEN 1
                    END) as visits_last_30_days,
                    AVG(CASE
                        WHEN checkout_time IS NOT NULL THEN
                            (julianday(checkout_time) - julianday(checkin_time)) * 24
                        ELSE NULL
                    END) as avg_duration_hours
                FROM checkins
                WHERE membership_id = ? AND organization_id = ?
            ''', (membership_id, org_id))
            checkin_stats = cursor.fetchone()

            # Convert to dict for easier template access
            if checkin_stats:
                checkin_stats = {
                    'total_visits': checkin_stats[0] or 0,
                    'visits_last_30_days': checkin_stats[1] or 0,
                    'avg_duration_hours': round(checkin_stats[2] or 0, 1)
                }
            else:
                checkin_stats = {
                    'total_visits': 0,
                    'visits_last_30_days': 0,
                    'avg_duration_hours': 0
                }
        except Exception as e:
            print(f"Error getting check-in statistics for member {membership_id}: {e}")
            checkin_stats = {
                'total_visits': 0,
                'visits_last_30_days': 0,
                'avg_duration_hours': 0
            }

        return render_template(
            'member_profile.html',
            member=member,
            days_until_expiry=days_until_expiry,
            expiry_status=expiry_status,
            prepaid_balance=prepaid_balance,
            recent_prepaid_transactions=recent_prepaid_transactions,
            current_checkin=current_checkin,
            recent_checkins=recent_checkins,
            checkin_stats=checkin_stats
        )

    except sqlite3.Error as e:
        print(f"Database error in member_profile for {membership_id}: {e}")
        flash(f"Database error: {e}", "danger")
        return redirect(url_for('members'))
    except Exception as e:
        print(f"Unexpected error in member_profile for {membership_id}: {e}")
        flash(f"An unexpected error occurred: {e}", "danger")
        return redirect(url_for('members'))

@app.route('/edit/<membership_id>', methods=['GET', 'POST'])
@require_login
def edit_member(membership_id):
    """Edit member with proper access control"""
    try:
        # Check access first
        if not can_access_member(membership_id):
            flash('Access denied to this member.', 'danger')
            return redirect(url_for('members'))
        
        db = get_db()
        cursor = db.cursor()

        if request.method == 'POST':
            name = request.form['name']
            email = request.form['email']
            phone = request.form['phone']
            membership_type = request.form['membership_type']
            expiration_date = request.form['expiration_date']
            photo = request.files.get('photo')
            remove_photo = request.form.get('remove_photo') == 'on'

            # Get current photo filename
            cursor.execute('SELECT photo_filename FROM members WHERE membership_id = ?', (membership_id,))
            current_photo = cursor.fetchone()
            current_photo_filename = current_photo[0] if current_photo else None

            new_photo_filename = current_photo_filename

            # Handle photo removal
            if remove_photo and current_photo_filename:
                delete_member_photo(membership_id)
                new_photo_filename = None

            # Handle new photo upload
            elif photo and photo.filename:
                # Delete old photo if exists
                if current_photo_filename:
                    delete_member_photo(membership_id)
                
                # Process and save new photo
                new_photo_filename = process_and_save_photo(photo, membership_id)
                if not new_photo_filename:
                    flash("Error processing new photo. Other changes saved.", "warning")
                    new_photo_filename = current_photo_filename

            cursor.execute('''
                UPDATE members
                SET name = ?, email = ?, phone = ?, membership_type = ?, expiration_date = ?, photo_filename = ?
                WHERE membership_id = ?
            ''', (name, email, phone, membership_type, expiration_date, new_photo_filename, membership_id))

            db.commit()
            flash("Member updated successfully!", "success")
            return redirect(url_for('member_profile', membership_id=membership_id))

        cursor.execute('''
            SELECT name, email, phone, membership_type, expiration_date, photo_filename
            FROM members WHERE membership_id = ?
        ''', (membership_id,))
        member = cursor.fetchone()

        if member:
            return render_template('edit_member.html', membership_id=membership_id, member=member)
        else:
            flash("Member not found.", "danger")
            return redirect(url_for('members'))

    except sqlite3.Error as e:
        flash(f"Database error: {e}", "danger")
        return redirect(url_for('members'))

@app.route('/delete/<membership_id>')
@require_login
def delete_member(membership_id):
    """Delete member with proper access control"""
    try:
        # Check access first
        if not can_access_member(membership_id):
            flash('Access denied to this member.', 'danger')
            return redirect(url_for('members'))
        
        db = get_db()
        cursor = db.cursor()

        # Get organization_id for proper deletion
        cursor.execute('SELECT organization_id FROM members WHERE membership_id = ?', (membership_id,))
        member_data = cursor.fetchone()
        
        if not member_data:
            flash("Member not found.", "danger")
            return redirect(url_for('members'))
        
        org_id = member_data[0] if isinstance(member_data, tuple) else member_data['organization_id']

        # Delete member and their related records with organization context
        cursor.execute('''
            DELETE FROM payments 
            WHERE membership_id = ? AND organization_id = ?
        ''', (membership_id, org_id))
        
        cursor.execute('''
            DELETE FROM notifications 
            WHERE membership_id = ? AND organization_id = ?
        ''', (membership_id, org_id))
        
        cursor.execute('''
            DELETE FROM prepaid_transactions 
            WHERE membership_id = ? AND organization_id = ?
        ''', (membership_id, org_id))
        
        cursor.execute('''
            DELETE FROM prepaid_balances 
            WHERE membership_id = ? AND organization_id = ?
        ''', (membership_id, org_id))
        
        cursor.execute('''
            DELETE FROM checkins 
            WHERE membership_id = ? AND organization_id = ?
        ''', (membership_id, org_id))
        
        cursor.execute('''
            DELETE FROM members 
            WHERE membership_id = ? AND organization_id = ?
        ''', (membership_id, org_id))

        db.commit()

        # Delete QR code file if it exists
        qr_path = f'static/qr_codes/{membership_id}.png'
        if os.path.exists(qr_path):
            os.remove(qr_path)

        # Delete photo file if it exists
        delete_member_photo(membership_id)

        flash("Member deleted successfully!", "success")
        return redirect(url_for('members'))

    except sqlite3.Error as e:
        flash(f"Delete error: {e}", "danger")
        return redirect(url_for('members'))

# ============================================================================
# FIXED PAYMENT ROUTES
# ============================================================================

@app.route('/payments/<membership_id>', methods=['GET', 'POST'])
@require_login
def payments(membership_id):
    """Enhanced payments route with prepaid payment option and proper access control"""
    try:
        # Check access first
        if not can_access_member(membership_id):
            flash('Access denied to this member.', 'danger')
            return redirect(url_for('members'))
        
        # Get member's organization
        db = get_db()
        cursor = db.cursor()
        
        cursor.execute('SELECT organization_id FROM members WHERE membership_id = ?', (membership_id,))
        member_data = cursor.fetchone()
        
        if not member_data:
            flash("Member not found.", "danger")
            return redirect(url_for('members'))
        
        org_id = member_data[0] if isinstance(member_data, tuple) else member_data['organization_id']

        if request.method == 'POST':
            payment_method = request.form.get('payment_method', 'cash')
            original_amount = float(request.form['amount'])
            notes = request.form['notes']
            discount_code = request.form.get('discount_code', '').strip()
            date = datetime.now().strftime('%Y-%m-%d')
            final_amount = original_amount
            discount_amount = 0

            # Apply discount if provided
            if discount_code:
                discount_info, error = validate_discount_code(discount_code, original_amount, membership_id)
                if discount_info:
                    final_amount = discount_info['final_amount']
                    discount_amount = discount_info['amount']

            if payment_method == 'prepaid':
                # Use prepaid balance
                admin_user_id = session.get('user_id')
                success, result = use_prepaid_balance(
                    membership_id, org_id, final_amount, admin_user_id, 
                    f"Payment: {notes}" if notes else "Membership payment"
                )
                
                if success:
                    # Record the payment in regular payments table too for tracking
                    cursor.execute('''
                        INSERT INTO payments (membership_id, organization_id, original_amount, amount, date, notes, discount_code, discount_amount, payment_type)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'prepaid')
                    ''', (membership_id, org_id, original_amount, final_amount, date, notes, discount_code, discount_amount))
                    
                    if discount_code and discount_info:
                        apply_discount(discount_info['id'], membership_id, discount_amount)
                    
                    flash(f"Payment processed using prepaid balance! Amount: {get_currency_symbol()}{final_amount:.2f}", "success")
                else:
                    flash(f"Prepaid payment failed: {result}", "danger")
            else:
                # Regular cash/card payment
                if discount_code and discount_info:
                    if apply_discount(discount_info['id'], membership_id, discount_amount):
                        cursor.execute('''
                            INSERT INTO payments (membership_id, organization_id, original_amount, amount, date, notes, discount_code, discount_amount)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ''', (membership_id, org_id, original_amount, final_amount, date, notes, discount_code, discount_amount))
                        flash("Payment with discount added successfully!", "success")
                    else:
                        flash("Payment added but discount application failed.", "warning")
                else:
                    cursor.execute('''
                        INSERT INTO payments (membership_id, organization_id, original_amount, amount, date, notes)
                        VALUES (?, ?, ?, ?, ?, ?)
                    ''', (membership_id, org_id, original_amount, final_amount, date, notes))
                    flash("Payment added successfully!", "success")

            # Update member status to active after successful payment
            cursor.execute('''
                UPDATE members 
                SET status = 'active', 
                    payment_status = 'Paid',
                    expiration_date = CASE 
                        WHEN membership_type = 'monthly' THEN date('now', '+1 month')
                        WHEN membership_type = 'quarterly' THEN date('now', '+3 months')
                        WHEN membership_type = 'annual' THEN date('now', '+1 year')
                        ELSE date('now', '+1 year')
                    END
                WHERE membership_id = ? AND organization_id = ?
            ''', (membership_id, org_id))

            db.commit()

        # Get all payments for the member
        cursor.execute('''
            SELECT amount, date, notes, discount_code, discount_amount, original_amount, payment_type
            FROM payments
            WHERE membership_id = ? AND organization_id = ?
            ORDER BY date DESC
        ''', (membership_id, org_id))
        payment_list = cursor.fetchall()
        
        # Get prepaid balance for payment option
        prepaid_balance = get_prepaid_balance(membership_id, org_id)

        return render_template('payments.html',
                             membership_id=membership_id,
                             payments=payment_list,
                             prepaid_balance=prepaid_balance,
                             currency_symbol=get_currency_symbol())

    except sqlite3.Error as e:
        flash(f"Payment error: {e}", "danger")
        return render_template('payments.html',
                             membership_id=membership_id,
                             payments=[],
                             prepaid_balance={'current_balance': 0},
                             currency_symbol=get_currency_symbol())
    except ValueError:
        flash("Invalid amount entered", "danger")
        return render_template('payments.html',
                             membership_id=membership_id,
                             payments=[],
                             prepaid_balance={'current_balance': 0},
                             currency_symbol=get_currency_symbol())

# ============================================================================
# ADDITIONAL UTILITY FUNCTIONS
# ============================================================================

def debug_user_permissions():
    """Debug function to check current user permissions"""
    print(f"Debug - User Session Data:")
    print(f"  user_id: {session.get('user_id')}")
    print(f"  username: {session.get('username')}")
    print(f"  organization_id: {session.get('organization_id')}")
    print(f"  is_admin: {session.get('is_admin')}")
    print(f"  is_superadmin: {session.get('is_superadmin')}")
    print(f"  is_global_superadmin: {session.get('is_global_superadmin')}")
    print(f"  is_global_superadmin(): {is_global_superadmin()}")
    print(f"  is_org_superadmin(): {is_org_superadmin()}")
    print(f"  get_user_organization_id(): {get_user_organization_id()}")

# Add this route for debugging (remove in production)
@app.route('/debug/permissions')
@require_login
def debug_permissions():
    """Debug route to check user permissions"""
    debug_user_permissions()
    
    permissions_html = f"""
    <html>
    <body style="font-family: Arial, sans-serif; padding: 20px;">
    <h1>User Permissions Debug</h1>
    <h2>Session Data:</h2>
    <ul>
        <li><strong>User ID:</strong> {session.get('user_id')}</li>
        <li><strong>Username:</strong> {session.get('username')}</li>
        <li><strong>Organization ID:</strong> {session.get('organization_id')}</li>
        <li><strong>Is Admin:</strong> {session.get('is_admin')}</li>
        <li><strong>Is Superadmin:</strong> {session.get('is_superadmin')}</li>
        <li><strong>Is Global Superadmin:</strong> {session.get('is_global_superadmin')}</li>
    </ul>
    
    <h2>Function Results:</h2>
    <ul>
        <li><strong>is_global_superadmin():</strong> {is_global_superadmin()}</li>
        <li><strong>is_org_superadmin():</strong> {is_org_superadmin()}</li>
        <li><strong>get_user_organization_id():</strong> {get_user_organization_id()}</li>
    </ul>
    
    <p><a href="/dashboard">← Back to Dashboard</a></p>
    </body>
    </html>
    """
    
    return permissions_html


######################################################################################################################

@app.route('/member_photo/<membership_id>')
@require_login
def member_photo(membership_id):
    """Serve member photo with proper validation and detailed logging"""
    try:
        print(f"\n🔍 Attempting to serve photo for member: {membership_id}")
        db = get_db()
        cursor = db.cursor()
        
        # Get organization ID from session
        org_id = session.get('organization_id')
        print(f"🔑 Session org_id: {org_id}")
        
        # Verify access to member
        if not can_access_organization_member(membership_id, org_id):
            print(f"❌ Access denied for member {membership_id} in org {org_id}")
            abort(404)
        
        # Query for member's photo filename
        cursor.execute('''
            SELECT photo_filename FROM members 
            WHERE membership_id = ? AND organization_id = ?
        ''', (membership_id, org_id))
        
        result = cursor.fetchone()
        print(f"📋 Database query result: {result}")
        
        if result and result[0]:  # If we have a photo filename
            filename = result[0]
            filepath = os.path.join(UPLOAD_FOLDER, filename)
            abs_filepath = os.path.abspath(filepath)
            print(f"📂 Looking for photo at: {abs_filepath}")
            
            if os.path.exists(filepath):
                print(f"✅ Found photo file, sending...")
                return send_file(filepath, mimetype='image/jpeg')
            else:
                print(f"❌ Photo file not found at: {abs_filepath}")
        else:
            print(f"ℹ️  No photo_filename found in database for member {membership_id}")
        
        # Fall back to default avatar
        default_path = 'static/images/default-avatar.png'
        abs_default_path = os.path.abspath(default_path)
        print(f"🔄 Falling back to default avatar at: {abs_default_path}")
        
        if os.path.exists(default_path):
            print("✅ Found default avatar, sending...")
            return send_file(default_path, mimetype='image/png')
        else:
            print(f"❌ Default avatar not found at: {abs_default_path}")
            abort(404)
            
    except Exception as e:
        import traceback
        print(f"🔥 Error in member_photo route: {str(e)}")
        traceback.print_exc()
        abort(404)


# Add route for QR code verification with photo
@app.route('/verify/<membership_id>')
def verify_member(membership_id):
    """Verify member by QR code scan - shows photo and details"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        cursor.execute('''
            SELECT m.membership_id, m.name, m.email, m.phone, m.membership_type, 
                   m.expiration_date, m.status, m.created_at, m.photo_filename,
                   o.name as organization_name
            FROM members m
            LEFT JOIN organizations o ON m.organization_id = o.id
            WHERE m.membership_id = ?
        ''', (membership_id,))
        
        member = cursor.fetchone()
        
        if not member:
            return render_template('verify_result.html', 
                                 member=None, 
                                 error="Member not found")
        
        # Calculate expiry information
        expiry_date = None
        days_diff = None
        expiry_status = 'unknown'
        
        if member[5]:  # expiration_date
            try:
                expiry_date = datetime.strptime(member[5], "%Y-%m-%d")
                today = datetime.now().date()
                days_diff = (expiry_date.date() - today).days
                
                if days_diff < 0:
                    expiry_status = 'expired'
                elif days_diff <= 7:
                    expiry_status = 'warning'
                else:
                    expiry_status = 'active'
                    
            except ValueError as e:
                print(f"Date parsing error for member {membership_id}: {e}")
                expiry_status = 'invalid'
        
        return render_template('verify_result.html',
                             member=member,
                             expiry_date=expiry_date,
                             days_diff=days_diff,
                             expiry_status=expiry_status,
                             error=None)
                             
    except sqlite3.Error as e:
        return render_template('verify_result.html', 
                             member=None, 
                             error=f"Database error: {e}")
    except Exception as e:
        return render_template('verify_result.html', 
                             member=None, 
                             error=f"Unexpected error: {e}")




@app.route('/card/<membership_id>')
@require_login
@require_member_access
def member_card(membership_id):
    try:
        db = get_db()
        cursor = db.cursor()
        
        cursor.execute('''
            SELECT membership_id, name, membership_type, email, phone, expiration_date, status, created_at, photo_filename, organization_id
            FROM members
            WHERE membership_id = ?
        ''', (membership_id,))
        
        member = cursor.fetchone()
        
        if not member:
            flash("Member not found.", "danger")
            return redirect(url_for('members'))
        
        # Calculate expiry information
        expiry_date = None
        days_diff = None
        expiry_status = 'unknown'
        
        if member[5]:  # expiration_date
            try:
                expiry_date = datetime.strptime(member[5], "%Y-%m-%d")
                today = datetime.now().date()
                days_diff = (expiry_date.date() - today).days
                
                if days_diff < 0:
                    expiry_status = 'expired'
                elif days_diff <= 7:
                    expiry_status = 'warning'
                else:
                    expiry_status = 'active'
                    
            except ValueError as e:
                print(f"Date parsing error for member {membership_id}: {e}")
                expiry_status = 'invalid'
        
        # Get organization's card design settings
        # First try to get organization_id from the member record
        member_org_id = member[9] if len(member) > 9 else None
        
        # Debug: Print values to understand what's happening
        print(f"DEBUG: Member data length: {len(member)}")
        print(f"DEBUG: Member organization_id: {member_org_id}")
        print(f"DEBUG: Session organization_id: {session.get('organization_id')}")
        
        # Use member's organization_id if available, otherwise use session organization_id
        org_id_to_use = member_org_id if member_org_id else session.get('organization_id')
        
        print(f"DEBUG: Organization ID to use: {org_id_to_use}")
        
        if org_id_to_use:
            cursor.execute('''
                SELECT card_company_name, card_primary_color, card_secondary_color
                FROM organizations
                WHERE id = ?
            ''', (org_id_to_use,))
            
            org_data = cursor.fetchone()
            org = {
                'card_company_name': org_data[0] if org_data and org_data[0] else 'MemberSync',
                'card_primary_color': org_data[1] if org_data and org_data[1] else '#667eea',
                'card_secondary_color': org_data[2] if org_data and org_data[2] else '#764ba2'
            }
        else:
            # Fallback to default values
            org = {
                'card_company_name': 'MemberSync',
                'card_primary_color': '#667eea',
                'card_secondary_color': '#764ba2'
            }
        
        return render_template("member_card.html",
                             member=member,
                             expiry_date=expiry_date,
                             days_diff=days_diff,
                             expiry_status=expiry_status,
                             org=org)
                             
    except sqlite3.Error as e:
        flash(f"Database error: {e}", "danger")
        return redirect(url_for('members'))
    except Exception as e:
        flash(f"Unexpected error: {e}", "danger")
        return redirect(url_for('members'))

# Add this route to your app.py file

@app.route('/send_digital_card_email/<membership_id>', methods=['POST'])
@require_login
@require_member_access
def send_digital_card_email(membership_id):
    """Send digital membership card via email"""
    try:
        # Get form data
        recipient_email = request.form.get('recipientEmail', '').strip()
        email_subject = request.form.get('emailSubject', '').strip()
        email_message = request.form.get('emailMessage', '').strip()
        
        # Validate inputs
        if not recipient_email or '@' not in recipient_email:
            return {'success': False, 'error': 'Valid email address is required'}
        
        if not email_subject:
            return {'success': False, 'error': 'Email subject is required'}
        
        # Get member information
        db = get_db()
        cursor = db.cursor()
        
        cursor.execute('''
            SELECT membership_id, name, email, phone, membership_type, 
                   expiration_date, status, created_at, organization_id
            FROM members 
            WHERE membership_id = ?
        ''', (membership_id,))
        
        member = cursor.fetchone()
        
        if not member:
            return {'success': False, 'error': 'Member not found'}
        
        # Check if user can access this member's organization
        member_org_id = member[8] if len(member) > 8 else member['organization_id']
        
        if not can_access_organization(member_org_id):
            return {'success': False, 'error': 'Access denied'}
        
        # Handle uploaded card image
        card_image = request.files.get('cardImage')
        
        if not card_image:
            return {'success': False, 'error': 'Card image is required'}
        
        # Save the image temporarily
        import tempfile
        import os
        
        temp_dir = tempfile.mkdtemp()
        image_path = os.path.join(temp_dir, f'card_{membership_id}.png')
        card_image.save(image_path)
        
        try:
            # Prepare email content
            member_name = member[1] if isinstance(member, tuple) else member['name']
            member_type = member[4] if isinstance(member, tuple) else member['membership_type']
            
            html_content = f"""
            <!DOCTYPE html>
            <html>
            <head>
                <meta charset="UTF-8">
                <style>
                    body {{
                        font-family: Arial, sans-serif;
                        line-height: 1.6;
                        color: #333;
                        max-width: 600px;
                        margin: 0 auto;
                        padding: 20px;
                    }}
                    .header {{
                        background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
                        color: white;
                        padding: 20px;
                        text-align: center;
                        border-radius: 10px 10px 0 0;
                    }}
                    .content {{
                        background: #f8f9fa;
                        padding: 20px;
                        border-radius: 0 0 10px 10px;
                    }}
                    .card-preview {{
                        text-align: center;
                        margin: 20px 0;
                        padding: 20px;
                        background: white;
                        border-radius: 10px;
                        box-shadow: 0 4px 8px rgba(0,0,0,0.1);
                    }}
                    .footer {{
                        text-align: center;
                        margin-top: 20px;
                        color: #666;
                        font-size: 14px;
                    }}
                    .btn {{
                        display: inline-block;
                        background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
                        color: white;
                        padding: 12px 25px;
                        text-decoration: none;
                        border-radius: 25px;
                        margin: 10px;
                    }}
                </style>
            </head>
            <body>
                <div class="header">
                    <h1>🎉 Your Digital Membership Card</h1>
                    <p>MemberSync Digital Membership System</p>
                </div>
                
                <div class="content">
                    <h2>Hello {member_name}!</h2>
                    
                    <p>{email_message}</p>
                    
                    <div class="card-preview">
                        <h3>📱 Your Digital Membership Card</h3>
                        <p><strong>Member ID:</strong> {membership_id}</p>
                        <p><strong>Membership Type:</strong> {member_type}</p>
                        <p><em>Your digital membership card is attached to this email as an image.</em></p>
                    </div>
                    
                    <h3>📋 How to use your digital card:</h3>
                    <ul>
                        <li>Save the attached image to your phone's photo gallery</li>
                        <li>Show the card at any of our locations</li>
                        <li>The QR code can be scanned for quick verification</li>
                        <li>Keep this email for your records</li>
                    </ul>
                    
                    <h3>💡 Tips:</h3>
                    <ul>
                        <li>Add the image to your phone's wallet app if supported</li>
                        <li>Take a screenshot for easy access</li>
                        <li>Print the card if you prefer a physical copy</li>
                    </ul>
                </div>
                
                <div class="footer">
                    <p>This email was sent from MemberSync Digital Membership System</p>
                    <p>If you have any questions, please contact our support team</p>
                    <p><em>Thank you for being a valued member!</em></p>
                </div>
            </body>
            </html>
            """
            
            # Send email with attachment
            success = send_email_with_attachment(
                recipient_email,
                email_subject,
                html_content,
                image_path,
                f'Digital_Membership_Card_{membership_id}.png'
            )
            
            if success:
                # Log the email notification
                cursor.execute('''
                    INSERT INTO notifications (membership_id, organization_id, type, message, sent_at)
                    VALUES (?, ?, ?, ?, ?)
                ''', (membership_id, member_org_id, 'digital_card_email', 
                      f'Digital card emailed to {recipient_email}', 
                      datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
                
                db.commit()
                
                return {'success': True, 'message': 'Digital card sent successfully!'}
            else:
                return {'success': False, 'error': 'Failed to send email. Please check email configuration.'}
                
        finally:
            # Clean up temporary file
            try:
                if os.path.exists(image_path):
                    os.remove(image_path)
                os.rmdir(temp_dir)
            except Exception as e:
                print(f"Error cleaning up temp files: {e}")
    
    except Exception as e:
        print(f"Error sending digital card email: {e}")
        return {'success': False, 'error': f'Server error: {str(e)}'}


def send_email_with_attachment(to_email, subject, html_content, attachment_path, attachment_name):
    """Send email with attachment using SMTP"""
    try:
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText
        from email.mime.base import MIMEBase
        from email import encoders
        import smtplib
        
        # Create message
        msg = MIMEMultipart()
        msg['From'] = EMAIL_ADDRESS
        msg['To'] = to_email
        msg['Subject'] = subject
        
        # Add HTML content
        msg.attach(MIMEText(html_content, 'html'))
        
        # Add attachment
        with open(attachment_path, 'rb') as attachment:
            part = MIMEBase('application', 'octet-stream')
            part.set_payload(attachment.read())
            
        encoders.encode_base64(part)
        part.add_header(
            'Content-Disposition',
            f'attachment; filename= {attachment_name}'
        )
        msg.attach(part)
        
        # Send email
        server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT)
        server.starttls()
        server.login(EMAIL_ADDRESS, EMAIL_PASSWORD)
        text = msg.as_string()
        server.sendmail(EMAIL_ADDRESS, to_email, text)
        server.quit()
        
        return True
        
    except Exception as e:
        print(f"Email sending error: {e}")
        return False

@app.route('/physical_card/<membership_id>')
@require_login
@require_member_access
def physical_card(membership_id):
    """Generate a physical wallet-sized membership card for printing"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        cursor.execute('''
            SELECT membership_id, name, email, phone, membership_type, 
                   expiration_date, status, created_at, organization_id
            FROM members 
            WHERE membership_id = ?
        ''', (membership_id,))
        
        member = cursor.fetchone()
        
        if not member:
            flash("Member not found.", "danger")
            return redirect(url_for('members'))
        
        # Calculate expiry status (optional for physical card)
        expiry_date = None
        days_diff = None
        expiry_status = 'unknown'
        
        if member[5]:  # expiration_date
            try:
                expiry_date = datetime.strptime(member[5], "%Y-%m-%d")
                today = datetime.now().date()
                days_diff = (expiry_date.date() - today).days
                
                if days_diff < 0:
                    expiry_status = 'expired'
                elif days_diff <= 7:
                    expiry_status = 'warning'
                else:
                    expiry_status = 'active'
                    
            except ValueError as e:
                print(f"Date parsing error for member {membership_id}: {e}")
                expiry_status = 'invalid'
        
        # Get organization's card design settings
        # First try to get organization_id from the member record
        member_org_id = member[8] if len(member) > 8 else None
        
        # Debug: Print values to understand what's happening
        print(f"DEBUG Physical Card: Member data length: {len(member)}")
        print(f"DEBUG Physical Card: Member organization_id: {member_org_id}")
        print(f"DEBUG Physical Card: Session organization_id: {session.get('organization_id')}")
        
        # Use member's organization_id if available, otherwise use session organization_id
        org_id_to_use = member_org_id if member_org_id else session.get('organization_id')
        
        print(f"DEBUG Physical Card: Organization ID to use: {org_id_to_use}")
        
        if org_id_to_use:
            cursor.execute('''
                SELECT card_primary_color, card_secondary_color, card_company_name
                FROM organizations
                WHERE id = ?
            ''', (org_id_to_use,))
            org_data = cursor.fetchone()
            
            org = {
                'card_primary_color': org_data[0] if org_data and org_data[0] else '#1e3c72',
                'card_secondary_color': org_data[1] if org_data and org_data[1] else '#2a5298',
                'card_company_name': org_data[2] if org_data and org_data[2] else 'MemberSync'
            }
        else:
            # Fallback to default values
            org = {
                'card_primary_color': '#1e3c72',
                'card_secondary_color': '#2a5298',
                'card_company_name': 'MemberSync'
            }
        
        # Render the physical card template
        return render_template("physical_card.html",
                             member=member,
                             org=org,
                             expiry_date=expiry_date,
                             days_diff=days_diff,
                             expiry_status=expiry_status)
                             
    except sqlite3.Error as e:
        flash(f"Database error: {e}", "danger")
        return redirect(url_for('members'))
    except Exception as e:
        flash(f"Unexpected error: {e}", "danger")
        return redirect(url_for('members'))


# Add this route for generating a standalone digital card page (for email links)
@app.route('/digital_card/<membership_id>')
def standalone_digital_card(membership_id):
    """Generate a standalone digital card page that can be shared via email link"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        cursor.execute('''
            SELECT membership_id, name, email, phone, membership_type, 
                   expiration_date, status, created_at
            FROM members 
            WHERE membership_id = ?
        ''', (membership_id,))
        
        member = cursor.fetchone()
        
        if not member:
            return "Member not found", 404
        
        # Calculate expiry status
        expiry_date = None
        days_diff = None
        expiry_status = 'unknown'
        
        if member[5]:  # expiration_date
            try:
                expiry_date = datetime.strptime(member[5], "%Y-%m-%d")
                today = datetime.now().date()
                days_diff = (expiry_date.date() - today).days
                
                if days_diff < 0:
                    expiry_status = 'expired'
                elif days_diff <= 7:
                    expiry_status = 'warning'
                else:
                    expiry_status = 'active'
                    
            except ValueError as e:
                print(f"Date parsing error for member {membership_id}: {e}")
                expiry_status = 'invalid'
        
        # Render the standalone digital card template
        return render_template("standalone_digital_card.html",
                             member=member,
                             expiry_date=expiry_date,
                             days_diff=days_diff,
                             expiry_status=expiry_status)
                             
    except sqlite3.Error as e:
        return f"Database error: {e}", 500
    except Exception as e:
        return f"Unexpected error: {e}", 500



@app.route('/renew/<membership_id>', methods=['GET', 'POST'])
@require_login
@require_member_access
def renew_membership(membership_id):
    try:
        db = get_db()
        cursor = db.cursor()

        if request.method == 'POST':
            cursor.execute('SELECT membership_type FROM members WHERE membership_id = ?', (membership_id,))
            member = cursor.fetchone()
            
            if member:
                membership_type = member[0]
                new_expiration = calculate_expiration_date(membership_type)
                
                cursor.execute('''
                    UPDATE members 
                    SET expiration_date = ?, status = 'active', notification_sent = 'no'
                    WHERE membership_id = ?
                ''', (new_expiration, membership_id))
                
                # Add renewal payment record
                amount = request.form.get('amount', 0)
                if amount:
                    cursor.execute('''
                        INSERT INTO payments (membership_id, organization_id, amount, date, notes, payment_type)
                        VALUES (?, ?, ?, ?, ?, 'renewal')
                    ''', (membership_id, session.get('organization_id'), amount, 
                          datetime.now().strftime('%Y-%m-%d'), 'Membership renewal'))
                
                db.commit()
                flash(f"Membership {membership_id} renewed successfully!", "success")
                return redirect(url_for('member_profile', membership_id=membership_id))

        cursor.execute('''
            SELECT membership_id, name, email, phone, membership_type, expiration_date, status
            FROM members WHERE membership_id = ?
        ''', (membership_id,))
        member = cursor.fetchone()

        if member:
            return render_template('renew_membership.html', member=member)
        else:
            flash("Member not found.", "danger")
            return redirect(url_for('members'))

    except sqlite3.Error as e:
        flash(f"Database error: {e}", "danger")
        return redirect(url_for('members'))

# ============================================================================
# ROUTES - ORGANIZATION MANAGEMENT
# ============================================================================

@app.route('/organizations')
@require_global_superadmin
def manage_organizations():
    """Global superadmin can manage all organizations"""
    db = get_db()
    cursor = db.cursor()

    try:
        cursor.execute('''
            SELECT 
                o.id,
                o.name,
                COALESCE(o.industry, '') as industry,
                o.created_at,
                COALESCE(o.status, 'active') as status
            FROM organizations o
            ORDER BY o.name
        ''')
        
        basic_orgs = cursor.fetchall()
        
        org_list = []
        for org in basic_orgs:
            org_id = org[0]
            
            # Get user count
            cursor.execute("SELECT COUNT(*) FROM users WHERE organization_id = ?", (org_id,))
            user_count = cursor.fetchone()[0] or 0
            
            # Get member count
            member_count = 0
            try:
                cursor.execute("SELECT COUNT(*) FROM members WHERE organization_id = ?", (org_id,))
                member_count = cursor.fetchone()[0] or 0
            except sqlite3.Error:
                pass
            
            # Get location count
            location_count = 0
            try:
                cursor.execute("SELECT COUNT(*) FROM locations WHERE organization_id = ?", (org_id,))
                location_count = cursor.fetchone()[0] or 0
            except sqlite3.Error:
                pass
            
            org_dict = {
                'id': org[0],
                'name': org[1] or '',
                'industry': org[2] or '',
                'created_at': org[3] or '',
                'status': org[4] or 'active',
                'is_active': (org[4] or 'active') == 'active',
                'user_count': user_count,
                'member_count': member_count,
                'location_count': location_count
            }
            org_list.append(org_dict)

        return render_template('manage_organizations.html', organizations=org_list)

    except sqlite3.Error as e:
        print(f"Database error: {e}")
        flash(f"Database error: {e}", "danger")
        return render_template('manage_organizations.html', organizations=[])
    except Exception as e:
        print(f"General error: {e}")
        flash(f"Error loading organizations: {e}", "danger")
        return render_template('manage_organizations.html', organizations=[])

@app.route('/update_org_location/<int:org_id>', methods=['POST'])
@require_login
def update_org_location(org_id):
    """Update organization location (debug endpoint)"""
    if not request.is_json:
        return jsonify({'error': 'Content-Type must be application/json'}), 400
    
    data = request.get_json()
    location = data.get('location')
    
    if not location:
        return jsonify({'error': 'Location is required'}), 400
    
    db = get_db()
    cursor = db.cursor()
    
    try:
        cursor.execute('''
            UPDATE organizations 
            SET location = ? 
            WHERE id = ?
        ''', (location, org_id))
        db.commit()
        
        return jsonify({
            'success': True,
            'message': f'Updated location for organization {org_id} to: {location}'
        })
    except Exception as e:
        db.rollback()
        return jsonify({'error': str(e)}), 500

@app.route('/debug_org_data/<int:org_id>')
@require_login
def debug_org_data(org_id):
    """Debug endpoint to check organization data and schema"""
    db = get_db()
    cursor = db.cursor()
    
    # Check if location column exists
    cursor.execute("PRAGMA table_info(organizations)")
    columns = [col[1] for col in cursor.fetchall()]
    
    # Get organization data
    cursor.execute('SELECT * FROM organizations WHERE id = ?', (org_id,))
    org_data = cursor.fetchone()
    
    # Get column names
    cursor.execute('PRAGMA table_info(organizations)')
    col_names = [col[1] for col in cursor.fetchall()]
    
    # Combine column names with data
    org_dict = dict(zip(col_names, org_data)) if org_data else {}
    
    return jsonify({
        'has_location_column': 'location' in columns,
        'organization_data': org_dict,
        'all_columns': columns
    })

@app.route('/create_organization', methods=['GET', 'POST'])
@require_global_superadmin
def create_organization():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        industry = request.form.get('industry', '').strip()
        location = request.form.get('location', '').strip()
        
        if not name:
            flash('Organization name is required', 'error')
            return render_template('create_organization.html', 
                                name=name, 
                                industry=industry,
                                location=location)
        
        db = get_db()
        cursor = db.cursor()
        try:
            cursor.execute("""
                INSERT INTO organizations (name, industry, location, status, created_at) 
                VALUES (?, ?, ?, 'active', CURRENT_TIMESTAMP)
            """, (name, industry, location))
            db.commit()
            flash("Organization created successfully!", "success")
            return redirect(url_for('manage_organizations'))
        except sqlite3.IntegrityError as e:
            db.rollback()
            if 'UNIQUE constraint failed: organizations.name' in str(e):
                flash('An organization with this name already exists', 'error')
            else:
                flash('Error creating organization. Please try again.', 'error')
            return render_template('create_organization.html', 
                                name=name, 
                                industry=industry,
                                location=location)
        
    return render_template('create_organization.html')

@app.route('/switch_organization/<int:org_id>')
@require_login
@require_global_superadmin
def switch_organization(org_id):
    """Switch to a different organization (Global Superadmin only)"""
    db = get_db()
    cursor = db.cursor()
    
    # Verify the organization exists
    cursor.execute('SELECT id, name FROM organizations WHERE id = ?', (org_id,))
    org = cursor.fetchone()
    
    if not org:
        flash('Organization not found', 'danger')
        return redirect(url_for('manage_organizations'))
    
    # Update session with new organization
    session['organization_id'] = org[0]
    session['organization_name'] = org[1]
    
    flash(f'Switched to organization: {org[1]}', 'success')
    return redirect(url_for('dashboard'))

@app.route('/organization/<int:org_id>')
@require_login
def view_organization(org_id):
    """View organization details"""
    db = get_db()
    cursor = db.cursor()
    
    is_global_superadmin_user = bool(session.get('is_global_superadmin'))
    user_org_id = session.get('organization_id')
    
    if isinstance(user_org_id, str) and user_org_id.isdigit():
        user_org_id = int(user_org_id)
    
    has_permission = is_global_superadmin_user or (user_org_id == org_id)
    
    if not has_permission:
        flash('You do not have permission to view this organization.', 'error')
        return redirect(url_for('dashboard'))
    
    try:
        cursor.execute('''
            SELECT o.id, o.name, o.industry, o.location, o.created_at, o.status,
                   COUNT(DISTINCT u.id) as user_count,
                   COUNT(DISTINCT m.id) as member_count,
                   COUNT(DISTINCT l.id) as location_count
            FROM organizations o
            LEFT JOIN users u ON o.id = u.organization_id
            LEFT JOIN members m ON o.id = m.organization_id
            LEFT JOIN locations l ON o.id = l.organization_id
            WHERE o.id = ?
            GROUP BY o.id, o.name, o.industry, o.location, o.created_at, o.status
        ''', (org_id,))
        
        org_data = cursor.fetchone()
        
        if not org_data:
            flash('Organization not found.', 'error')
            return redirect(url_for('dashboard'))
        
        organization = {
            'id': org_data[0],
            'name': org_data[1],
            'industry': org_data[2],
            'location': org_data[3],
            'created_at': org_data[4],
            'status': org_data[5],
            'user_count': org_data[6],
            'member_count': org_data[7],
            'location_count': org_data[8]
        }
        
        # Get recent data
        cursor.execute('''
            SELECT id, name, address, city, state
            FROM locations
            WHERE organization_id = ?
            ORDER BY name
        ''', (org_id,))
        locations = [dict(zip([col[0] for col in cursor.description], row)) 
                    for row in cursor.fetchall()]
        
        cursor.execute('''
            SELECT id, username, email, created_at, is_admin
            FROM users
            WHERE organization_id = ?
            ORDER BY created_at DESC
            LIMIT 5
        ''', (org_id,))
        recent_users = [dict(zip([col[0] for col in cursor.description], row)) 
                       for row in cursor.fetchall()]
        
        cursor.execute('''
            SELECT id, membership_id, name as first_name, '' as last_name, 
                   email, created_at
            FROM members
            WHERE organization_id = ?
            ORDER BY created_at DESC
            LIMIT 5
        ''', (org_id,))
        recent_members = []
        for row in cursor.fetchall():
            member_dict = dict(zip([col[0] for col in cursor.description], row))
            name_parts = member_dict['first_name'].split(' ', 1)
            member_dict['first_name'] = name_parts[0]
            member_dict['last_name'] = name_parts[1] if len(name_parts) > 1 else ''
            recent_members.append(member_dict)
        
        return render_template('view_organization.html',
                             organization=organization,
                             locations=locations,
                             recent_users=recent_users,
                             recent_members=recent_members)
        
    except sqlite3.Error as e:
        flash(f"Database error: {e}", "danger")
        return redirect(url_for('dashboard'))

@app.route('/organization/<int:org_id>/edit', methods=['GET', 'POST'])
@require_login
def edit_organization(org_id):
    """Edit organization details"""
    db = get_db()
    cursor = db.cursor()
    
    is_global_superadmin_user = bool(session.get('is_global_superadmin'))
    user_org_id = session.get('organization_id')
    is_admin = bool(session.get('is_admin'))
    
    if isinstance(user_org_id, str) and user_org_id.isdigit():
        user_org_id = int(user_org_id)
    
    has_permission = is_global_superadmin_user or (user_org_id == org_id and is_admin)
    
    if not has_permission:
        flash('You do not have permission to edit this organization.', 'error')
        return redirect(url_for('dashboard'))
    
    cursor.execute('SELECT * FROM organizations WHERE id = ?', (org_id,))
    org_data = cursor.fetchone()
    
    if not org_data:
        flash('Organization not found.', 'error')
        return redirect(url_for('manage_organizations') if is_global_superadmin_user else url_for('dashboard'))
    
    organization = dict(zip([col[0] for col in cursor.description], org_data))
    
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        industry = request.form.get('industry', '').strip()
        location = request.form.get('location', '').strip()
        
        if not name:
            flash('Organization name is required.', 'error')
        else:
            try:
                cursor.execute('SELECT id FROM organizations WHERE name = ? AND id != ?', (name, org_id))
                if cursor.fetchone():
                    flash('An organization with this name already exists.', 'error')
                else:
                    cursor.execute('''
                        UPDATE organizations 
                        SET name = ?, industry = ?, location = ?
                        WHERE id = ?
                    ''', (name, industry, location, org_id))
                    
                    db.commit()
                    flash('Organization updated successfully!', 'success')
                    
                    if is_global_superadmin_user:
                        return redirect(url_for('manage_organizations'))
                    else:
                        return redirect(url_for('dashboard'))
                        
            except sqlite3.IntegrityError as e:
                flash('Error updating organization. Please try again.', 'error')
                print(f"Database error: {e}")
    
    return render_template('edit_organization.html', organization=organization)

@app.route('/organization/<int:org_id>/delete', methods=['POST'])
@require_global_superadmin
def delete_organization(org_id):
    """Delete an organization"""
    db = get_db()
    cursor = db.cursor()
    
    try:
        cursor.execute("SELECT name FROM organizations WHERE id = ?", (org_id,))
        org = cursor.fetchone()
        
        if not org:
            flash("Organization not found.", "danger")
            return redirect(url_for('manage_organizations'))
        
        cursor.execute("SELECT COUNT(*) FROM members WHERE organization_id = ?", (org_id,))
        member_count = cursor.fetchone()[0]
        
        cursor.execute("SELECT COUNT(*) FROM users WHERE organization_id = ? AND (is_admin = 1 OR is_superadmin = 1)", (org_id,))
        admin_user_count = cursor.fetchone()[0]
        
        cursor.execute("SELECT COUNT(*) FROM users WHERE organization_id = ? AND is_admin = 0 AND is_superadmin = 0 AND is_global_superadmin = 0", (org_id,))
        regular_user_count = cursor.fetchone()[0]
        
        if member_count > 0 or regular_user_count > 0:
            flash(f"Cannot delete organization '{org[0]}'. It has {member_count} members and {regular_user_count} regular users.", "danger")
            return redirect(url_for('manage_organizations'))
        
        cursor.execute("DELETE FROM organizations WHERE id = ?", (org_id,))
        db.commit()
        
        flash(f"Organization '{org[0]}' deleted successfully.", "success")
        
    except sqlite3.Error as e:
        db.rollback()
        flash(f"Error deleting organization: {e}", "danger")
    
    return redirect(url_for('manage_organizations'))

@app.route('/organization/<int:org_id>/activate', methods=['POST'])
@require_global_superadmin
def activate_organization(org_id):
    """Activate an organization"""
    db = get_db()
    cursor = db.cursor()
    
    try:
        cursor.execute("SELECT name FROM organizations WHERE id = ?", (org_id,))
        org = cursor.fetchone()
        
        if not org:
            flash("Organization not found.", "danger")
            return redirect(url_for('manage_organizations'))
        
        cursor.execute("UPDATE organizations SET status = 'active' WHERE id = ?", (org_id,))
        db.commit()
        
        flash(f"Organization '{org[0]}' activated successfully.", "success")
            
    except sqlite3.Error as e:
        db.rollback()
        flash(f"Error activating organization: {e}", "danger")
    
    return redirect(url_for('manage_organizations'))

@app.route('/organization/<int:org_id>/deactivate', methods=['POST'])
@require_global_superadmin
def deactivate_organization(org_id):
    """Deactivate an organization"""
    db = get_db()
    cursor = db.cursor()
    
    try:
        cursor.execute("SELECT name FROM organizations WHERE id = ?", (org_id,))
        org = cursor.fetchone()
        
        if not org:
            flash("Organization not found.", "danger")
            return redirect(url_for('manage_organizations'))
        
        cursor.execute("UPDATE organizations SET status = 'inactive' WHERE id = ?", (org_id,))
        db.commit()
        
        flash(f"Organization '{org[0]}' deactivated successfully.", "success")
            
    except sqlite3.Error as e:
        db.rollback()
        flash(f"Error deactivating organization: {e}", "danger")
    
    return redirect(url_for('manage_organizations'))

# ============================================================================
# ROUTES - NOTIFICATIONS AND COMMUNICATION
# ============================================================================

@app.route('/notifications')
@require_login
def notifications():
    """View notifications with organization filtering"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        org_filter, org_params = get_notifications_query_filter()
        
        query = '''
            SELECT n.membership_id, m.name, n.type, n.message, n.sent_at, n.organization_id
            FROM notifications n
            JOIN members m ON n.membership_id = m.membership_id AND n.organization_id = m.organization_id
        '''
        
        params = list(org_params)
        
        if org_filter:
            query += ' ' + org_filter
        
        query += ' ORDER BY n.sent_at DESC LIMIT 50'
        
        cursor.execute(query, params)
        notifications_list = cursor.fetchall()
        
        return render_template('notifications.html', notifications=notifications_list)
        
    except sqlite3.Error as e:
        flash(f"Database error: {e}", "danger")
        return render_template('notifications.html', notifications=[])

@app.route('/clear_notifications')
@require_login
def clear_notifications():
    """Clear notifications with organization filtering"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        org_filter, org_params = get_notifications_query_filter()
        
        if org_filter:
            delete_query = 'DELETE FROM notifications ' + org_filter
            cursor.execute(delete_query, org_params)
        else:
            cursor.execute('DELETE FROM notifications')
        
        db.commit()
        flash("Notification history has been cleared.", "success")
        
    except sqlite3.Error as e:
        flash(f"Error clearing notifications: {e}", "danger")
    
    return redirect(url_for('notifications'))

@app.route('/communication')
@require_login
def communication_center():
    organization_id = session.get('organization_id')
    if not organization_id:
        flash("Organization not found. Please contact administrator.", "danger")
        return redirect(url_for('dashboard'))
    
    try:
        db = get_db()
        cursor = db.cursor()
        
        cursor.execute('''
            SELECT membership_id, name, email, phone, membership_type, status
            FROM members 
            WHERE organization_id = ?
            ORDER BY name
        ''', (organization_id,))
        members = cursor.fetchall()
        
        cursor.execute('''
            SELECT n.membership_id, m.name, n.type, n.message, n.sent_at
            FROM notifications n
            JOIN members m ON n.membership_id = m.membership_id
            WHERE n.type LIKE 'bulk_%' AND n.organization_id = ?
            ORDER BY n.sent_at DESC
            LIMIT 10
        ''', (organization_id,))
        recent_communications = cursor.fetchall()
        
        return render_template('communication_center.html', 
                             members=members, 
                             recent_communications=recent_communications)
    
    except sqlite3.Error as e:
        flash(f"Database error: {e}", "danger")
        return render_template('communication_center.html', members=[], recent_communications=[])

@app.route('/send_message', methods=['POST'])
@require_login
def send_message():
    organization_id = session.get('organization_id')
    if not organization_id:
        flash("Organization not found. Please contact administrator.", "danger")
        return redirect(url_for('communication_center'))
    
    try:
        selected_members = request.form.getlist('selected_members')
        message_type = request.form.get('message_type')
        subject = request.form.get('subject', '')
        message_content = request.form.get('message_content', '')
        
        if not selected_members:
            flash("Please select at least one member.", "warning")
            return redirect(url_for('communication_center'))
        
        if not message_content:
            flash("Please enter a message.", "warning")
            return redirect(url_for('communication_center'))
        
        db = get_db()
        cursor = db.cursor()
        
        placeholders = ','.join(['?' for _ in selected_members])
        cursor.execute(f'''
            SELECT membership_id, name, email, phone
            FROM members 
            WHERE membership_id IN ({placeholders}) AND organization_id = ?
        ''', selected_members + [organization_id])
        
        members_data = cursor.fetchall()
        
        if len(members_data) != len(selected_members):
            flash("Some selected members don't belong to your organization.", "danger")
            return redirect(url_for('communication_center'))
        
        email_recipients = []
        sms_recipients = []
        
        for member in members_data:
            member_id, name, email, phone = member
            
            personalized_message = message_content.replace('[NAME]', name).replace('[MEMBER_ID]', member_id)
            
            if message_type in ['email', 'both'] and email:
                email_recipients.append(email)
            
            if message_type in ['sms', 'both'] and phone:
                if validate_phone_number(phone):
                    sms_recipients.append(phone)
        
        email_sent = 0
        email_failed = 0
        sms_sent = 0
        sms_failed = 0
        
        if message_type in ['email', 'both'] and email_recipients:
            formatted_message = message_content.replace('\n', '<br>')
            html_message = f"""
            <html>
            <body>
                <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto;">
                <h2 style="color: #0d6efd;">MemberSync Message</h2>
                <div style="background: #f8f9fa; padding: 20px; border-radius: 8px;">
                    {formatted_message}
                </div>
                <br>
                <p style="color: #6c757d; font-size: 14px;">
                    Best regards,<br>
                    MemberSync Team
                </p>
            </div>
        </body>
        </html>
        """
    
            for email in email_recipients:
                if send_email_notification(email, subject, html_message):
                    email_sent += 1
                else:
                    email_failed += 1
        
        if message_type in ['sms', 'both'] and sms_recipients:
            sms_message = message_content[:160] + "..." if len(message_content) > 160 else message_content
            for phone in sms_recipients:
                formatted_phone = format_cameroon_phone(phone)
                if formatted_phone and send_sms_notification(formatted_phone, sms_message):
                    sms_sent += 1
                else:
                    sms_failed += 1
        
        # Log communication
        for member_id in selected_members:
            log_message = f"Subject: {subject}\nMessage: {message_content[:100]}...\nSent: {email_sent + sms_sent}, Failed: {email_failed + sms_failed}"
            cursor.execute('''
                INSERT INTO notifications (membership_id, organization_id, type, message, sent_at)
                VALUES (?, ?, ?, ?, ?)
            ''', (member_id, organization_id, f'bulk_{message_type}', log_message, 
                  datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
        
        db.commit()
        
        total_sent = email_sent + sms_sent
        total_failed = email_failed + sms_failed
        
        if total_sent > 0:
            flash(f"✅ Message sent successfully! Delivered: {total_sent}, Failed: {total_failed}", "success")
        else:
            flash("❌ Failed to send messages. Please check your configuration.", "danger")
    
    except Exception as e:
        flash(f"Error sending message: {e}", "danger")
    
    return redirect(url_for('communication_center'))

# ============================================================================
# ROUTES - DISCOUNT MANAGEMENT
# ============================================================================

@app.route('/discounts')
@require_login
def manage_discounts():
    try:
        db = get_db()
        cursor = db.cursor()
        
        org_id = session.get('organization_id')
        cursor.execute('''
            SELECT id, code, description, discount_type, discount_value, 
                   min_amount, max_uses, current_uses, start_date, end_date, status
            FROM discounts 
            WHERE organization_id = ?
            ORDER BY created_at DESC
        ''', (org_id,))
        discounts = cursor.fetchall()
        
        return render_template('manage_discounts.html', discounts=discounts)
    
    except sqlite3.Error as e:
        flash(f"Database error: {e}", "danger")
        return render_template('manage_discounts.html', discounts=[])

@app.route('/create_discount', methods=['GET', 'POST'])
@require_login
def create_discount():
    if request.method == 'POST':
        try:
            code = request.form['code'].upper().strip()
            description = request.form['description']
            discount_type = request.form['discount_type']
            discount_value = float(request.form['discount_value'])
            min_amount = float(request.form.get('min_amount', 0))
            max_uses = request.form.get('max_uses')
            start_date = request.form.get('start_date')
            end_date = request.form.get('end_date')
            
            if discount_type == 'percentage' and (discount_value <= 0 or discount_value > 100):
                flash("Percentage discount must be between 1-100", "danger")
                return render_template('create_discount.html')
            
            if discount_type == 'fixed' and discount_value <= 0:
                flash("Fixed discount must be greater than 0", "danger")
                return render_template('create_discount.html')
            
            db = get_db()
            cursor = db.cursor()
            
            org_id = session.get('organization_id')
            cursor.execute('''
                INSERT INTO discounts (code, description, discount_type, discount_value, 
                                     min_amount, max_uses, start_date, end_date, organization_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (code, description, discount_type, discount_value, min_amount, 
                  int(max_uses) if max_uses else None, start_date if start_date else None, 
                  end_date if end_date else None, org_id))
            
            db.commit()
            flash("Discount code created successfully!", "success")
            return redirect(url_for('manage_discounts'))
            
        except ValueError:
            flash("Invalid numeric values", "danger")
        except sqlite3.IntegrityError:
            flash("Discount code already exists", "danger")
        except Exception as e:
            flash(f"Error creating discount: {e}", "danger")
    
    return render_template('create_discount.html')

@app.route('/validate_discount_ajax', methods=['POST'])
@require_login
def validate_discount_ajax():
    """AJAX endpoint to validate discount codes"""
    try:
        data = request.get_json()
        code = data.get('code', '').strip()
        amount = float(data.get('amount', 0))
        membership_id = data.get('membership_id')
        
        if not code:
            return {'valid': False, 'message': 'Please enter a discount code'}
        
        discount_info, error = validate_discount_code(code, amount, membership_id)
        
        if discount_info:
            return {
                'valid': True,
                'discount': discount_info,
                'message': f'Discount applied! You save {get_currency_symbol()}{discount_info["amount"]:.2f}'
            }
        else:
            return {'valid': False, 'message': error}
            
    except Exception as e:
        return {'valid': False, 'message': f'Error: {e}'}

# ============================================================================
# ROUTES - SETTINGS AND UTILITIES
# ============================================================================

@app.route('/settings', methods=['GET', 'POST'])
@require_login
def admin_settings():
    """Enhanced admin settings with card design options"""
    # Get organization ID
    org_id = session.get('organization_id')
    if not org_id:
        flash("Organization not found. Please log in again.", "danger")
        return redirect(url_for('login'))
    
    # Get database connection
    db = get_db()
    cursor = db.cursor()
    if request.method == 'POST':
        try:
            if 'save_general' in request.form:
                # Handle general settings form submission
                currency_symbol = request.form.get('currency_symbol', '').strip()
                currency_code = request.form.get('currency_code', 'USD').strip()
                default_language = request.form.get('default_language', 'en').strip()
                
                # Validation
                if not currency_symbol:
                    flash("Currency symbol is required.", "danger")
                    return redirect(url_for('admin_settings'))
                
                if len(currency_symbol) > 5:
                    flash("Currency symbol must be 5 characters or less.", "danger")
                    return redirect(url_for('admin_settings'))
                
                if currency_code not in ['USD', 'EUR', 'GBP', 'XAF']:
                    flash("Invalid currency code selected.", "danger")
                    return redirect(url_for('admin_settings'))
                
                if default_language not in ['en', 'fr', 'es']:
                    flash("Invalid language selected.", "danger")
                    return redirect(url_for('admin_settings'))
                
                # Update settings
                updates_made = []
                errors = []
                
                # Update currency symbol
                if update_setting('currency_symbol', currency_symbol, org_id):
                    updates_made.append("Currency symbol")
                else:
                    errors.append("currency symbol")
                
                # Update currency code
                if update_setting('currency_code', currency_code, org_id):
                    updates_made.append("Currency code")
                else:
                    errors.append("currency code")
                
                # Update default language
                if update_setting('default_language', default_language, org_id):
                    updates_made.append("Default language")
                    # Immediately update session language
                    session['language'] = default_language
                else:
                    errors.append("default language")
                
                # Provide feedback
                if updates_made and not errors:
                    flash("✅ General settings updated successfully!", "success")
                elif updates_made and errors:
                    flash(f"⚠️ Partially updated: {', '.join(updates_made)}. Failed: {', '.join(errors)}", "warning")
                else:
                    flash("❌ Failed to update general settings. Please try again.", "danger")
                
            elif 'save_card' in request.form:
                # Handle card design form submission
                card_company_name = request.form.get('card_company_name', '').strip()
                card_primary_color = request.form.get('card_primary_color', '#667eea').strip()
                card_secondary_color = request.form.get('card_secondary_color', '#764ba2').strip()
                
                # Validate colors (simple regex for hex colors)
                import re
                if not re.match(r'^#([A-Fa-f0-9]{6}|[A-Fa-f0-9]{3})$', card_primary_color):
                    flash("Invalid primary color format. Please use a valid hex color code.", "danger")
                    return redirect(url_for('admin_settings') + '#card')
                    
                if not re.match(r'^#([A-Fa-f0-9]{6}|[A-Fa-f0-9]{3})$', card_secondary_color):
                    flash("Invalid secondary color format. Please use a valid hex color code.", "danger")
                    return redirect(url_for('admin_settings') + '#card')
                
                try:
                    # Update organization with card design settings
                    cursor.execute('''
                        UPDATE organizations 
                        SET card_company_name = ?, 
                            card_primary_color = ?, 
                            card_secondary_color = ?
                        WHERE id = ?
                    ''', (card_company_name, card_primary_color, card_secondary_color, org_id))
                    
                    db.commit()
                    flash("✅ Card design settings saved successfully!", "success")
                    
                except Exception as e:
                    db.rollback()
                    flash(f"❌ Error saving card design: {str(e)}", "danger")
                    print(f"Card design save error: {e}")
                
                # Redirect back to card tab after saving
                return redirect(url_for('admin_settings') + '#card')
        
        except Exception as e:
            flash(f"❌ Error updating settings: {str(e)}", "danger")
            print(f"Settings update error: {e}")
        
        return redirect(url_for('admin_settings'))
    
    # GET request - display current settings
    try:
        # Get current organization's card design settings
        cursor.execute('''
            SELECT card_company_name, card_primary_color, card_secondary_color
            FROM organizations 
            WHERE id = ?
        ''', (org_id,))
        
        org_data = cursor.fetchone()
        card_company_name = org_data[0] if org_data and org_data[0] else ''
        card_primary_color = org_data[1] if org_data and org_data[1] else '#667eea'
        card_secondary_color = org_data[2] if org_data and org_data[2] else '#764ba2'
        
        # Get current general settings
        current_symbol = get_setting('currency_symbol', '$', org_id) or '$'
        current_code = get_setting('currency_code', 'USD', org_id) or 'USD'
        current_language = get_setting('default_language', 'en', org_id) or 'en'
        
        # Ensure current_language is valid
        if current_language not in ['en', 'fr', 'es']:
            current_language = 'en'
        
        # Define available currencies
        currencies = [
            ('$', 'USD', 'US Dollar'),
            ('€', 'EUR', 'Euro'),
            ('£', 'GBP', 'British Pound'),
            ('XAF', 'XAF', 'Central African Franc')
        ]
        
        # Define available languages
        languages = {
            'en': 'English',
            'fr': 'Français',
            'es': 'Español'
        }
        
        return render_template('admin_settings.html',
                             current_symbol=current_symbol,
                             current_code=current_code,
                             current_language=current_language,
                             currencies=currencies,
                             LANGUAGES=languages,
                             card_company_name=card_company_name,
                             card_primary_color=card_primary_color,
                             card_secondary_color=card_secondary_color)
        
    except Exception as e:
        flash(f"Error loading settings: {str(e)}", "danger")
        print(f"Settings load error: {e}")
        
        # Return with safe defaults
        return render_template('admin_settings.html',
                             current_symbol='$',
                             current_code='USD',
                             current_language='en',
                             currencies=[('$', 'USD', 'US Dollar')],
                             LANGUAGES={'en': 'English'})

# Add a route to force refresh settings
@app.route('/refresh-settings')
@require_login
def refresh_settings():
    """Force refresh settings and redirect to dashboard"""
    try:
        org_id = session.get('organization_id')
        if org_id:
            # Get fresh settings from database
            current_language = get_setting('default_language', 'en', org_id) or 'en'
            session['language'] = current_language
        
        flash("Settings refreshed successfully!", "success")
    except Exception as e:
        flash(f"Error refreshing settings: {e}", "warning")
    
    return redirect(url_for('dashboard'))

# Enhanced setting functions with better error handling
def get_setting(key, default_value=None, organization_id=None):
    """Get a setting value from the database with enhanced error handling"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        if organization_id:
            cursor.execute('SELECT setting_value FROM settings WHERE setting_key = ? AND organization_id = ?', 
                         (key, organization_id))
        else:
            cursor.execute('SELECT setting_value FROM global_settings WHERE setting_key = ?', (key,))
        
        result = cursor.fetchone()
        if result:
            return result[0] if isinstance(result, tuple) else result['setting_value']
        else:
            return default_value
            
    except sqlite3.Error as e:
        print(f"Database error getting setting {key}: {e}")
        return default_value
    except Exception as e:
        print(f"Error getting setting {key}: {e}")
        return default_value

def update_setting(key, value, organization_id=None):
    """Update a setting value in the database with enhanced error handling"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        if organization_id:
            # Check if setting exists
            cursor.execute('SELECT id FROM settings WHERE setting_key = ? AND organization_id = ?', 
                         (key, organization_id))
            exists = cursor.fetchone()
            
            if exists:
                cursor.execute('''
                    UPDATE settings 
                    SET setting_value = ?, updated_at = datetime('now')
                    WHERE setting_key = ? AND organization_id = ?
                ''', (value, key, organization_id))
            else:
                cursor.execute('''
                    INSERT INTO settings (setting_key, setting_value, organization_id, updated_at)
                    VALUES (?, ?, ?, datetime('now'))
                ''', (key, value, organization_id))
        else:
            # Global setting
            cursor.execute('''
                INSERT OR REPLACE INTO global_settings (setting_key, setting_value, updated_at)
                VALUES (?, ?, datetime('now'))
            ''', (key, value))
        
        db.commit()
        print(f"✅ Successfully updated setting {key} = {value}")  # Debug log
        return True
        
    except sqlite3.Error as e:
        print(f"Database error updating setting {key}: {e}")
        try:
            db.rollback()
        except:
            pass
        return False
    except Exception as e:
        print(f"Error updating setting {key}: {e}")
        return False

# Add a debug route to check settings
@app.route('/debug/check-settings')
@require_login
def debug_check_settings():
    """Debug route to check current settings"""
    try:
        db = get_db()
        cursor = db.cursor()
        org_id = session.get('organization_id')
        
        # Check if settings table exists
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='settings'")
        settings_table_exists = cursor.fetchone() is not None
        
        # Get all settings for this org
        if settings_table_exists and org_id:
            cursor.execute('SELECT setting_key, setting_value, updated_at FROM settings WHERE organization_id = ?', (org_id,))
            org_settings = cursor.fetchall()
        else:
            org_settings = []
        
        # Check global settings
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='global_settings'")
        global_table_exists = cursor.fetchone() is not None
        
        if global_table_exists:
            cursor.execute('SELECT setting_key, setting_value, updated_at FROM global_settings')
            global_settings = cursor.fetchall()
        else:
            global_settings = []
        
        html = f"""
        <html>
        <head><title>Settings Debug</title></head>
        <body style="font-family: Arial, sans-serif; padding: 20px;">
        <h1>Settings Debug Information</h1>
        
        <h2>Organization ID: {org_id}</h2>
        
        <h3>Table Status:</h3>
        <ul>
            <li>Settings table exists: {'Yes' if settings_table_exists else 'No'}</li>
            <li>Global settings table exists: {'Yes' if global_table_exists else 'No'}</li>
        </ul>
        
        <h3>Organization Settings ({len(org_settings)} found):</h3>
        <table border="1" style="border-collapse: collapse; width: 100%;">
            <tr><th>Key</th><th>Value</th><th>Updated At</th></tr>
        """
        
        for setting in org_settings:
            html += f"<tr><td>{setting[0]}</td><td>{setting[1]}</td><td>{setting[2]}</td></tr>"
        
        html += f"""
        </table>
        
        <h3>Global Settings ({len(global_settings)} found):</h3>
        <table border="1" style="border-collapse: collapse; width: 100%;">
            <tr><th>Key</th><th>Value</th><th>Updated At</th></tr>
        """
        
        for setting in global_settings:
            html += f"<tr><td>{setting[0]}</td><td>{setting[1]}</td><td>{setting[2]}</td></tr>"
        
        html += """
        </table>
        
        <h3>Test Current Values:</h3>
        <ul>
        """
        
        html += f"<li>Currency Symbol: '{get_setting('currency_symbol', '$', org_id)}'</li>"
        html += f"<li>Currency Code: '{get_setting('currency_code', 'USD', org_id)}'</li>"
        html += f"<li>Default Language: '{get_setting('default_language', 'en', org_id)}'</li>"
        
        html += """
        </ul>
        
        <br>
        <a href="/settings">← Back to Settings</a>
        </body>
        </html>
        """
        
        return html
        
    except Exception as e:
        return f"<html><body><h1>Error: {e}</h1><a href='/settings'>← Back to Settings</a></body></html>"

# Add this route to create missing settings tables
@app.route('/debug/create-settings-tables')
@require_login
def create_settings_tables():
    """Create settings tables if they don't exist"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        # Create settings table for organization-specific settings
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS settings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                setting_key TEXT NOT NULL,
                setting_value TEXT NOT NULL,
                organization_id INTEGER NOT NULL,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (organization_id) REFERENCES organizations(id) ON DELETE CASCADE,
                UNIQUE(setting_key, organization_id)
            )
        ''')
        
        # Create global_settings table for system-wide settings
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS global_settings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                setting_key TEXT UNIQUE NOT NULL,
                setting_value TEXT NOT NULL,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        db.commit()
        
        return """
        <html>
        <body style="font-family: Arial, sans-serif; padding: 20px;">
        <h1>✅ Settings Tables Created Successfully!</h1>
        
        <p>Both <code>settings</code> and <code>global_settings</code> tables have been created.</p>
        
        <h3>Next Steps:</h3>
        <ol>
            <li><a href="/debug/check-settings">Check current settings</a></li>
            <li><a href="/settings">Go to Settings page</a></li>
            <li>Try updating your currency and language settings</li>
        </ol>
        
        <a href="/dashboard">← Back to Dashboard</a>
        </body>
        </html>
        """
        
    except Exception as e:
        return f"""
        <html>
        <body style="font-family: Arial, sans-serif; padding: 20px;">
        <h1>❌ Error Creating Settings Tables</h1>
        <p>Error: {str(e)}</p>
        <a href="/dashboard">← Back to Dashboard</a>
        </body>
        </html>
        """

@app.route('/set_language/<language>')
def set_language(language=None):
    if language and language in LANGUAGES:
        session['language'] = language
        if session.get('admin'):
            org_id = session.get('organization_id')
            update_setting('default_language', language, org_id)
    
    return redirect(request.referrer or url_for('dashboard'))

@app.route('/export')
@require_login
def export_members():
    try:
        db = get_db()
        cursor = db.cursor()
        
        if is_global_superadmin():
            cursor.execute('''
                SELECT membership_id, name, email, phone, membership_type, 
                       expiration_date, status, organization_id
                FROM members ORDER BY organization_id, created_at DESC
            ''')
            filename = "all_members_export.csv"
        else:
            admin_org_id = session.get('organization_id')
            if not admin_org_id:
                flash("Organization ID not found in session.", "danger")
                return redirect(url_for('members'))
            
            cursor.execute('''
                SELECT membership_id, name, email, phone, membership_type, 
                       expiration_date, status, organization_id
                FROM members 
                WHERE organization_id = ? 
                ORDER BY created_at DESC
            ''', (admin_org_id,))
            filename = f"org_{admin_org_id}_members_export.csv"
        
        members = cursor.fetchall()
        
        csv_content = "Membership ID,Name,Email,Phone,Membership Type,Expiration Date,Status,Organization ID\n"
        
        for m in members:
            csv_content += ",".join(str(field) if field else "" for field in m) + "\n"
        
        return Response(
            csv_content,
            mimetype="text/csv",
            headers={"Content-disposition": f"attachment; filename={filename}"}
        )
    except sqlite3.Error as e:                                                                                                                     
        flash(f"Export error: {e}", "danger")                                                                                                      
        return redirect(url_for('members'))

@app.route('/test_email')
@require_login
def test_email():
    test_email_address = "nextsmiles44@gmail.com"

    html_content = f"""
    <html>
    <body>
        <h2>Email Configuration Test</h2>
        <p>If you're reading this, your email configuration is working correctly!</p>
        <p>Timestamp: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</p>
    </body>
    </html>
    """

    success = send_email_notification(
        test_email_address,
        "�� MemberSync Email Test",
        html_content
    )

    if success:
        flash("✅ Test email sent successfully! Check your inbox.", "success")
    else:
        flash("❌ Test email failed. Check the console for error details.", "danger")

    return redirect(url_for('dashboard'))

@app.route('/send_manual_reminder/<membership_id>')
@require_login
@require_member_access
def send_manual_reminder(membership_id):
    try:
        db = get_db()
        cursor = db.cursor()
        
        cursor.execute('''
            SELECT name, email, phone, membership_type, expiration_date
            FROM members WHERE membership_id = ?
        ''', (membership_id,))
        
        member = cursor.fetchone()
        
        if member:
            name, email, phone, membership_type, expiration_date = member
            exp_date = datetime.strptime(expiration_date, '%Y-%m-%d').strftime('%B %d, %Y')
            
            email_subject = f"🔔 Membership Renewal Reminder - {membership_id}"
            email_message = f"""
            <html>
            <body>
                <h2>Membership Renewal Reminder</h2>
                <p>Dear {name},</p>
                <p>This is a friendly reminder that your <strong>{membership_type}</strong> membership (ID: {membership_id}) expires on <strong>{exp_date}</strong>.</p>
                <p>Please contact us to renew your membership.</p>
                <p>Thank you!</p>
                <br>
                <p>Best regards,<br>MemberSync Team</p>
            </body>
            </html>
            """
            
            email_sent = False
            if email:
                email_sent = send_email_notification(email, email_subject, email_message)
            
            org_id = session.get('organization_id')
            cursor.execute('''
                INSERT INTO notifications (membership_id, organization_id, type, message, sent_at)
                VALUES (?, ?, ?, ?, ?)
            ''', (membership_id, org_id, 'manual_reminder', 
                  f"Manual reminder sent - Email: {email_sent}", 
                  datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
            
            db.commit()
            
            if email_sent:
                flash("Reminder sent successfully!", "success")
            else:
                flash("Failed to send reminder. Check email configuration.", "warning")
        else:
            flash("Member not found.", "danger")
            
    except Exception as e:
        flash(f"Error sending reminder: {e}", "danger")
    
    return redirect(url_for('member_profile', membership_id=membership_id))

# ============================================================================
# SCHEDULER FUNCTIONS
# ============================================================================

def check_expiring_memberships():
    """Check for memberships expiring in the next 7 days"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        cursor.execute('''
            SELECT id, task_name, task_type, message_content, schedule_time, organization_id
            FROM scheduled_tasks
            WHERE status = 'active'
        ''')
        
        tasks = cursor.fetchall()
        
        for task in tasks:
            task_id, task_name, task_type, message_content, schedule_time, organization_id = task
            
            if task_type == 'inactive':
                cursor.execute('''
                    SELECT membership_id, name, email, phone
                    FROM members 
                    WHERE status = 'active' 
                    AND organization_id = ?
                    AND datetime(created_at) < datetime('now', '-30 days')
                ''', (organization_id,))
                inactive_members = cursor.fetchall()
                
                for member in inactive_members:
                    member_id, name, email, phone = member
                    personalized_message = message_content.replace('[NAME]', name).replace('[MEMBER_ID]', member_id)
                    
                    if email:
                        send_email_notification(email, f"We Miss You - {task_name}", personalized_message)
                    if phone and validate_phone_number(phone):
                        send_sms_notification(format_cameroon_phone(phone), personalized_message[:160])
            
            elif task_type == 'custom':
                cursor.execute('''
                    SELECT membership_id, name, email, phone
                    FROM members 
                    WHERE status = 'active' AND organization_id = ?
                ''', (organization_id,))
                all_members = cursor.fetchall()
                
                for member in all_members:
                    member_id, name, email, phone = member
                    personalized_message = message_content.replace('[NAME]', name).replace('[MEMBER_ID]', member_id)
                    
                    if email:
                        send_email_notification(email, task_name, personalized_message)
                    if phone and validate_phone_number(phone):
                        send_sms_notification(format_cameroon_phone(phone), personalized_message[:160])
    
    except Exception as e:
        print(f"Error running scheduled tasks: {e}")

def run_scheduler():
    """Run the scheduler in a separate thread"""
    schedule.every().day.at("09:00").do(check_expiring_memberships)
    
    while True:
        schedule.run_pending()
        time.sleep(3600)

# ============================================================================
# DEVELOPMENT/DEBUG ROUTES (REMOVE IN PRODUCTION)
# ============================================================================

@app.route('/create-initial-admin')
def create_initial_admin():
    """One-time route to create the first global admin (remove after use)"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        cursor.execute('SELECT COUNT(*) FROM users WHERE is_global_superadmin = 1')
        admin_count = cursor.fetchone()[0]
        
        if admin_count > 0:
            return """
            <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 50px auto; padding: 20px; background: #f8f9fa; border-radius: 10px;">
                <h2 style="color: #dc3545;">❌ Access Denied</h2>
                <p>Global admin already exists. This route is no longer available for security reasons.</p>
                <p><a href="/login" style="color: #007bff; text-decoration: none;">← Back to Login</a></p>
            </div>
            """
        
        username = "globaladmin"
        password = "TempPass123!"
        email = "admin@membersync.local"
        
        password_hash = generate_password_hash(password, method='pbkdf2:sha256')
        
        cursor.execute('''
            INSERT INTO users (username, email, password_hash, organization_id, 
                             is_admin, is_superadmin, is_global_superadmin)
            VALUES (?, ?, ?, 1, 1, 1, 1)
        ''', (username, email, password_hash))
        
        db.commit()
        
        return f"""
        <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 50px auto; padding: 20px; background: #d4edda; border: 1px solid #c3e6cb; border-radius: 10px;">
            <h2 style="color: #155724;">✅ Initial Global Admin Created Successfully!</h2>
            <div style="background: white; padding: 15px; border-radius: 5px; margin: 15px 0;">
                <p><strong>Username:</strong> <code>{username}</code></p>
                <p><strong>Password:</strong> <code>{password}</code></p>
                <p><strong>Email:</strong> <code>{email}</code></p>
            </div>
            <div style="background: #fff3cd; border: 1px solid #ffeaa7; padding: 10px; border-radius: 5px; margin: 15px 0;">
                <p><strong style="color: #856404;">⚠️ IMPORTANT SECURITY NOTICE:</strong></p>
                <ul style="color: #856404; margin: 10px 0;">
                    <li>Log in immediately and change the password</li>
                    <li>Update the email address to your actual email</li>
                    <li>This route will be disabled after first use</li>
                    <li>Remove this route from production code</li>
                </ul>
            </div>
            <p style="text-align: center;">
                <a href="/login" style="background: #007bff; color: white; padding: 10px 20px; text-decoration: none; border-radius: 5px; display: inline-block;">
                    🔐 Login Now
                </a>
            </p>
        </div>
        """
        
    except Exception as e:
        return f"""
        <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 50px auto; padding: 20px; background: #f8d7da; border: 1px solid #f5c6cb; border-radius: 10px;">
            <h2 style="color: #721c24;">❌ Error</h2>
            <p>Error creating initial admin: {e}</p>
            <p><a href="/login" style="color: #007bff; text-decoration: none;">← Back to Login</a></p>
        </div>
        """
##############################################################################

# Add this debug route to your app.py (remove after debugging)
@app.route('/debug/check-db')
def debug_check_db():
    """Debug route to check database status"""
    try:
        db = get_db()
        cursor = db.cursor()

        # Check if organizations table exists and has data
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='organizations'")
        org_table_exists = cursor.fetchone() is not None

        # Check if users table exists and has data
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='users'")
        users_table_exists = cursor.fetchone() is not None

        # Check organizations
        if org_table_exists:
            cursor.execute("SELECT id, name FROM organizations LIMIT 5")
            organizations = cursor.fetchall()
        else:
            organizations = []

        # Check users
        if users_table_exists:
            cursor.execute("SELECT id, username, email, organization_id, is_global_superadmin FROM users LIMIT 5")
            users = cursor.fetchall()
        else:
            users = []

        # Check for global admin specifically
        if users_table_exists:
            cursor.execute("SELECT username, email, organization_id, is_global_superadmin FROM users WHERE username = 'globaladmin'")
            global_admin = cursor.fetchone()
        else:
            global_admin = None

        debug_info = f"""
        <html>
        <head><title>Database Debug Info</title></head>
        <body style="font-family: Arial, sans-serif; padding: 20px;">
        <h1>Database Debug Information</h1>

        <h2>Table Status:</h2>
        <ul>
            <li>Organizations table exists: <strong>{'Yes' if org_table_exists else 'No'}</strong></li>
            <li>Users table exists: <strong>{'Yes' if users_table_exists else 'No'}</strong></li>
        </ul>

        <h2>Organizations ({len(organizations)} found):</h2>
        <ul>
        """

        for org in organizations:
            debug_info += f"<li>ID: {org[0]}, Name: {org[1]}</li>"

        debug_info += f"""
        </ul>

        <h2>Users ({len(users)} found):</h2>
        <ul>
        """

        for user in users:
            debug_info += f"<li>ID: {user[0]}, Username: {user[1]}, Email: {user[2]}, Org ID: {user[3]}, Global Admin: {user[4]}</li>"

        debug_info += f"""
        </ul>

        <h2>Global Admin Status:</h2>
        """

        if global_admin:
            debug_info += f"""
            <div style="background: #d4edda; padding: 15px; border-radius: 5px;">
                <strong>✅ Global Admin Found:</strong><br>
                Username: {global_admin[0]}<br>
                Email: {global_admin[1]}<br>
                Organization ID: {global_admin[2]}<br>
                Is Global Superadmin: {global_admin[3]}
            </div>
            """
        else:
            debug_info += """
            <div style="background: #f8d7da; padding: 15px; border-radius: 5px;">
                <strong>❌ No Global Admin Found</strong>
            </div>
            """

        debug_info += """
        <br>
        <a href="/login">← Back to Login</a>
        </body>
        </html>
        """

        return debug_info

    except Exception as e:
        return f"""
        <html>
        <body style="font-family: Arial, sans-serif; padding: 20px;">
        <h1>Database Error</h1>
        <div style="background: #f8d7da; padding: 15px; border-radius: 5px; color: #721c24;">
            <strong>Error:</strong> {str(e)}
        </div>
        <br>
        <a href="/login">← Back to Login</a>
        </body>
        </html>
        """

#############################################################################

# Add this route to manually initialize the database
@app.route('/debug/init-db')
def debug_init_db():
    """Manually initialize database and create global admin"""
    try:
        # Force initialize database
        init_db()

        # Check if global admin was created
        db = get_db()
        cursor = db.cursor()

        cursor.execute("SELECT username, email FROM users WHERE username = 'globaladmin'")
        global_admin = cursor.fetchone()

        if global_admin:
            return f"""
            <html>
            <body style="font-family: Arial, sans-serif; padding: 20px;">
            <h1>✅ Database Initialized Successfully!</h1>
            <div style="background: #d4edda; padding: 15px; border-radius: 5px;">
                <h3>Global Admin Created:</h3>
                <p><strong>Username:</strong> {global_admin[0]}</p>
                <p><strong>Password:</strong> ChangeMe123!</p>
                <p><strong>Email:</strong> {global_admin[1]}</p>
            </div>
            <br>
            <a href="/login" style="background: #007bff; color: white; padding: 10px 20px; text-decoration: none; border-radius: 5px;">
                Go to Login
            </a>
            </body>
            </html>
            """
        else:
            return """
            <html>
            <body style="font-family: Arial, sans-serif; padding: 20px;">
            <h1>❌ Database Initialization Failed</h1>
            <p>Global admin was not created. Check the console for errors.</p>
            <a href="/login">← Back to Login</a>
            </body>
            </html>
            """

    except Exception as e:
        return f"""
        <html>
        <body style="font-family: Arial, sans-serif; padding: 20px;">
        <h1>❌ Database Initialization Error</h1>
        <div style="background: #f8d7da; padding: 15px; border-radius: 5px; color: #721c24;">
            <strong>Error:</strong> {str(e)}
        </div>
        <a href="/login">← Back to Login</a>
        </body>
        </html>
        """


# Add this route to your app.py to fix the database schema
@app.route('/debug/fix-schema')
def fix_database_schema():
    """Fix missing columns in the database"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        messages = []
        
        # Check and add missing columns to users table
        cursor.execute("PRAGMA table_info(users)")
        columns = [column[1] for column in cursor.fetchall()]
        
        # Add missing columns if they don't exist
        if 'is_global_superadmin' not in columns:
            cursor.execute('ALTER TABLE users ADD COLUMN is_global_superadmin INTEGER DEFAULT 0')
            messages.append("✅ Added is_global_superadmin column")
        else:
            messages.append("ℹ️ is_global_superadmin column already exists")
        
        if 'is_superadmin' not in columns:
            cursor.execute('ALTER TABLE users ADD COLUMN is_superadmin INTEGER DEFAULT 0')
            messages.append("✅ Added is_superadmin column")
        else:
            messages.append("ℹ️ is_superadmin column already exists")
        
        if 'is_admin' not in columns:
            cursor.execute('ALTER TABLE users ADD COLUMN is_admin INTEGER DEFAULT 0')
            messages.append("✅ Added is_admin column")
        else:
            messages.append("ℹ️ is_admin column already exists")
        
        # Check organizations table
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='organizations'")
        if not cursor.fetchone():
            cursor.execute('''
                CREATE TABLE organizations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT UNIQUE NOT NULL,
                    industry TEXT,
                    status TEXT DEFAULT 'active',  
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            messages.append("✅ Created organizations table")
        
        # Check if Global Admin Organization exists
        cursor.execute('SELECT id FROM organizations WHERE id = 1')
        if not cursor.fetchone():
            cursor.execute('''
                INSERT INTO organizations (id, name, industry, status)
                VALUES (1, 'Global System Administration', 'System Management', 'active')
            ''')
            messages.append("✅ Created Global Admin Organization")
        else:
            messages.append("ℹ️ Global Admin Organization already exists")
        
        # Check if global admin user exists
        cursor.execute('SELECT id FROM users WHERE username = ? AND organization_id = 1', ('globaladmin',))
        if not cursor.fetchone():
            password_hash = generate_password_hash('ChangeMe123!')
            cursor.execute('''
                INSERT INTO users (username, email, password_hash, organization_id, is_admin, is_superadmin, is_global_superadmin)
                VALUES (?, ?, ?, 1, 1, 1, 1)
            ''', ('globaladmin', 'admin@system.local', password_hash))
            messages.append("✅ Created global admin user")
        else:
            # Update existing user to have proper permissions
            cursor.execute('''
                UPDATE users 
                SET is_admin = 1, is_superadmin = 1, is_global_superadmin = 1, organization_id = 1
                WHERE username = ? AND organization_id = 1
            ''', ('globaladmin',))
            messages.append("✅ Updated global admin user permissions")
        
        db.commit()
        
        # Verify the fix
        cursor.execute('SELECT username, email, is_admin, is_superadmin, is_global_superadmin FROM users WHERE username = ?', ('globaladmin',))
        admin_user = cursor.fetchone()
        
        html_response = f"""
        <html>
        <head>
            <title>Database Schema Fixed</title>
            <style>
                body {{ font-family: Arial, sans-serif; padding: 20px; }}
                .success {{ background: #d4edda; padding: 15px; border-radius: 5px; margin: 10px 0; }}
                .info {{ background: #d1ecf1; padding: 15px; border-radius: 5px; margin: 10px 0; }}
                .credential-box {{ background: #fff3cd; border: 1px solid #ffeaa7; padding: 15px; border-radius: 5px; margin: 15px 0; }}
                .btn {{ background: #007bff; color: white; padding: 10px 20px; text-decoration: none; border-radius: 5px; display: inline-block; margin: 10px 5px; }}
            </style>
        </head>
        <body>
            <h1>🔧 Database Schema Fixed!</h1>
            
            <h2>Changes Made:</h2>
            <ul>
        """
        
        for message in messages:
            html_response += f"<li>{message}</li>"
        
        html_response += """
            </ul>
            
            <div class="credential-box">
                <h3>🔑 Login Credentials:</h3>
        """
        
        if admin_user:
            html_response += f"""
                <p><strong>Username:</strong> {admin_user[0]}</p>
                <p><strong>Password:</strong> ChangeMe123!</p>
                <p><strong>Email:</strong> {admin_user[1]}</p>
                <p><strong>Permissions:</strong> Admin: {admin_user[2]}, Superadmin: {admin_user[3]}, Global Superadmin: {admin_user[4]}</p>
            """
        
        html_response += """
            </div>
            
            <h3>Next Steps:</h3>
            <ol>
                <li>Go to the login page</li>
                <li>Use the credentials above</li>
                <li>Change the password immediately after login</li>
            </ol>
            
            <a href="/login" class="btn">🔐 Go to Login</a>
            <a href="/debug/check-db" class="btn">🔍 Check Database Status</a>
        </body>
        </html>
        """
        
        return html_response
        
    except Exception as e:
        return f"""
        <html>
        <body style="font-family: Arial, sans-serif; padding: 20px;">
        <h1>❌ Schema Fix Error</h1>
        <div style="background: #f8d7da; padding: 15px; border-radius: 5px; color: #721c24;">
            <strong>Error:</strong> {str(e)}
        </div>
        <p>You may need to delete the database.db file and restart the application.</p>
        <a href="/login">← Back to Login</a>
        </body>
        </html>
        """
##############################################################################

# Add these missing routes to your app.py

# ============================================================================
# MISSING ROUTES - ADD THESE TO YOUR APP.PY
# ============================================================================

@app.route('/schedule_message', methods=['GET', 'POST'])
@require_login
def schedule_message():
    """Schedule messages for later delivery"""
    if request.method == 'POST':
        try:
            task_name = request.form.get('task_name', '').strip()
            task_type = request.form.get('task_type', '')
            message_content = request.form.get('message_content', '').strip()
            schedule_time = request.form.get('schedule_time', '')

            if not all([task_name, task_type, message_content]):
                flash('All fields are required for scheduling messages.', 'danger')
                return render_template('schedule_message.html')

            org_id = session.get('organization_id')

            db = get_db()
            cursor = db.cursor()

            cursor.execute('''
                INSERT INTO scheduled_tasks (task_name, task_type, message_content, schedule_time, organization_id)
                VALUES (?, ?, ?, ?, ?)
            ''', (task_name, task_type, message_content, schedule_time, org_id))

            db.commit()
            flash('Message scheduled successfully!', 'success')
            return redirect(url_for('communication_center'))

        except Exception as e:
            flash(f'Error scheduling message: {e}', 'danger')

    return render_template('schedule_message.html')

@app.route('/scheduled_tasks')
@require_login
def scheduled_tasks():
    """View and manage scheduled tasks"""
    try:
        db = get_db()
        cursor = db.cursor()

        org_id = session.get('organization_id')
        cursor.execute('''
            SELECT id, task_name, task_type, message_content, schedule_time, status, created_at
            FROM scheduled_tasks
            WHERE organization_id = ?
            ORDER BY created_at DESC
        ''', (org_id,))

        tasks = cursor.fetchall()
        return render_template('scheduled_tasks.html', tasks=tasks)

    except Exception as e:
        flash(f'Error loading scheduled tasks: {e}', 'danger')
        return render_template('scheduled_tasks.html', tasks=[])

@app.route('/delete_scheduled_task/<int:task_id>', methods=['POST'])
@require_login
def delete_scheduled_task(task_id):
    """Delete a scheduled task"""
    try:
        db = get_db()
        cursor = db.cursor()

        org_id = session.get('organization_id')
        cursor.execute('DELETE FROM scheduled_tasks WHERE id = ? AND organization_id = ?', (task_id, org_id))
        db.commit()

        flash('Scheduled task deleted successfully!', 'success')
    except Exception as e:
        flash(f'Error deleting task: {e}', 'danger')

    return redirect(url_for('scheduled_tasks'))

@app.route('/reports')
@require_login
def reports():
    """Generate various reports"""
    try:
        db = get_db()
        cursor = db.cursor()

        org_filter, org_params = get_members_query_filter()

        # Member statistics
        cursor.execute(f'''
            SELECT
                COUNT(*) as total,
                COUNT(CASE WHEN status = 'active' THEN 1 END) as active,
                COUNT(CASE WHEN status = 'expired' THEN 1 END) as expired
            FROM members m
            {org_filter}
        ''', org_params)
        member_stats = cursor.fetchone()

        # Payment statistics
        payment_filter, payment_params = get_payments_query_filter()
        cursor.execute(f'''
            SELECT
                COUNT(*) as total_payments,
                COALESCE(SUM(amount), 0) as total_amount,
                COALESCE(AVG(amount), 0) as avg_amount
            FROM payments p
            {payment_filter}
        ''', payment_params)
        payment_stats = cursor.fetchone()

        return render_template('reports.html',
                             member_stats=member_stats,
                             payment_stats=payment_stats)

    except Exception as e:
        flash(f'Error generating reports: {e}', 'danger')
        return render_template('reports.html', member_stats=None, payment_stats=None)

@app.route('/analytics')
@require_login
def analytics():
    """View analytics dashboard"""
    try:
        db = get_db()
        cursor = db.cursor()

        org_filter, org_params = get_members_query_filter()

        # Monthly member registrations
        cursor.execute(f'''
            SELECT strftime('%Y-%m', created_at) as month, COUNT(*) as count
            FROM members m
            {org_filter}
            GROUP BY month
            ORDER BY month DESC
            LIMIT 12
        ''', org_params)
        monthly_registrations = cursor.fetchall()

        # Membership type distribution
        cursor.execute(f'''
            SELECT membership_type, COUNT(*) as count
            FROM members m
            {org_filter}
            GROUP BY membership_type
        ''', org_params)
        membership_distribution = cursor.fetchall()

        return render_template('analytics.html',
                             monthly_registrations=monthly_registrations,
                             membership_distribution=membership_distribution)

    except Exception as e:
        flash(f'Error loading analytics: {e}', 'danger')
        return render_template('analytics.html',
                             monthly_registrations=[],
                             membership_distribution=[])

@app.route('/profile')
@require_login
def user_profile():
    """User profile page"""
    try:
        db = get_db()
        cursor = db.cursor()

        user_id = session.get('user_id')
        cursor.execute('''
            SELECT u.*, o.name as organization_name
            FROM users u
            LEFT JOIN organizations o ON u.organization_id = o.id
            WHERE u.id = ?
        ''', (user_id,))

        user = cursor.fetchone()
        return render_template('user_profile.html', user=user)

    except Exception as e:
        flash(f'Error loading profile: {e}', 'danger')
        return redirect(url_for('dashboard'))

@app.route('/update_profile', methods=['POST'])
@require_login
def update_profile():
    """Update user profile"""
    try:
        user_id = session.get('user_id')
        email = request.form.get('email', '').strip()
        current_password = request.form.get('current_password', '')
        new_password = request.form.get('new_password', '')

        db = get_db()
        cursor = db.cursor()

        # Verify current password if changing password
        if new_password:
            cursor.execute('SELECT password_hash FROM users WHERE id = ?', (user_id,))
            user = cursor.fetchone()

            if not user or not check_password_hash(user[0], current_password):
                flash('Current password is incorrect.', 'danger')
                return redirect(url_for('user_profile'))

            # Update with new password
            new_password_hash = generate_password_hash(new_password)
            cursor.execute('''
                UPDATE users SET email = ?, password_hash = ?
                WHERE id = ?
            ''', (email, new_password_hash, user_id))

            flash('Profile and password updated successfully!', 'success')
        else:
            # Update only email
            cursor.execute('UPDATE users SET email = ? WHERE id = ?', (email, user_id))
            flash('Profile updated successfully!', 'success')

        db.commit()

    except Exception as e:
        flash(f'Error updating profile: {e}', 'danger')

    return redirect(url_for('user_profile'))

@app.route('/bulk_actions')
@require_login
def bulk_actions():
    """Bulk actions page for members"""
    try:
        db = get_db()
        cursor = db.cursor()

        org_filter, org_params = get_members_query_filter()
        cursor.execute(f'''
            SELECT membership_id, name, email, phone, status
            FROM members m
            {org_filter}
            ORDER BY name
        ''', org_params)

        members = cursor.fetchall()
        return render_template('bulk_actions.html', members=members)

    except Exception as e:
        flash(f'Error loading bulk actions: {e}', 'danger')
        return render_template('bulk_actions.html', members=[])

@app.route('/process_bulk_action', methods=['POST'])
@require_login
def process_bulk_action():
    """Process bulk actions on members"""
    try:
        action = request.form.get('action')
        selected_members = request.form.getlist('selected_members')

        if not selected_members:
            flash('Please select at least one member.', 'warning')
            return redirect(url_for('bulk_actions'))

        db = get_db()
        cursor = db.cursor()
        org_id = session.get('organization_id')

        if action == 'activate':
            placeholders = ','.join(['?' for _ in selected_members])
            cursor.execute(f'''
                UPDATE members SET status = 'active'
                WHERE membership_id IN ({placeholders}) AND organization_id = ?
            ''', selected_members + [org_id])
            flash(f'Activated {len(selected_members)} members.', 'success')

        elif action == 'deactivate':
            placeholders = ','.join(['?' for _ in selected_members])
            cursor.execute(f'''
                UPDATE members SET status = 'inactive'
                WHERE membership_id IN ({placeholders}) AND organization_id = ?
            ''', selected_members + [org_id])
            flash(f'Deactivated {len(selected_members)} members.', 'success')

        elif action == 'delete':
            placeholders = ','.join(['?' for _ in selected_members])
            # Delete related records first
            cursor.execute(f'''
                DELETE FROM payments
                WHERE membership_id IN ({placeholders}) AND organization_id = ?
            ''', selected_members + [org_id])
            cursor.execute(f'''
                DELETE FROM notifications
                WHERE membership_id IN ({placeholders}) AND organization_id = ?
            ''', selected_members + [org_id])
            cursor.execute(f'''
                DELETE FROM members
                WHERE membership_id IN ({placeholders}) AND organization_id = ?
            ''', selected_members + [org_id])
            flash(f'Deleted {len(selected_members)} members.', 'success')

        db.commit()

    except Exception as e:
        flash(f'Error processing bulk action: {e}', 'danger')

    return redirect(url_for('bulk_actions'))

@app.route('/api/validate_discount', methods=['POST'])
@require_login
def api_validate_discount():
    """API endpoint for discount validation"""
    try:
        data = request.get_json()
        code = data.get('code', '').strip()
        amount = float(data.get('amount', 0))
        membership_id = data.get('membership_id')

        discount_info, error = validate_discount_code(code, amount, membership_id)

        if discount_info:
            return {
                'success': True,
                'discount': {
                    'code': discount_info['code'],
                    'type': discount_info['type'],
                    'value': discount_info['value'],
                    'amount': discount_info['amount'],
                    'final_amount': discount_info['final_amount']
                }
            }
        else:
            return {'success': False, 'error': error}

    except Exception as e:
        return {'success': False, 'error': str(e)}

@app.route('/debug/test-db')
def test_db_connection():
    try:
        db = get_db()
        cursor = db.cursor()
        cursor.execute("SELECT 1")
        result = cursor.fetchone()
        return f"Database connection successful: {result}"
    except Exception as e:
        return f"Database connection failed: {str(e)}"




##############################################################################

# Add this function to your app.py file and call it before app.run()

def fix_database_schema():
    """Fix missing columns in the database"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        # Check if organizations table exists
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='organizations'")
        if cursor.fetchone():
            # Add location column to organizations table if it doesn't exist
            try:
                cursor.execute('ALTER TABLE organizations ADD COLUMN location TEXT')
                print("✅ Added 'location' column to organizations table")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e):
                    raise
                print("ℹ️ 'location' column already exists in organizations table")
                
        db.commit()
        return True
    except Exception as e:
        print(f"❌ Error fixing database schema: {e}")
        db.rollback()
        return False

@app.route('/fix_org_location')
def fix_org_location():
    """Manually add location column to organizations table if it doesn't exist"""
    try:
        with sqlite3.connect(DATABASE, timeout=20.0) as conn:
            cursor = conn.cursor()
            # Check if location column exists
            cursor.execute("PRAGMA table_info(organizations)")
            columns = [column[1] for column in cursor.fetchall()]
            
            if 'location' not in columns:
                print("Adding 'location' column to organizations table...")
                cursor.execute('ALTER TABLE organizations ADD COLUMN location TEXT')
                conn.commit()
                return "Successfully added 'location' column to organizations table"
            else:
                return "'location' column already exists in organizations table"
    except Exception as e:
        return f"Error: {str(e)}"

def fix_database_schema():
    """Fix missing columns in existing database"""
    try:
        with sqlite3.connect(DATABASE, timeout=20.0) as conn:
            cursor = conn.cursor()
            
            print("🔧 Checking and fixing database schema...")
            
            # First check if any tables exist at all
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
            existing_tables = [row[0] for row in cursor.fetchall()]
            
            if not existing_tables:
                print("ℹ️  No tables found. Will run full initialization...")
                return True  # Let init_db() handle everything
            
            print(f"Found existing tables: {existing_tables}")
            
            # Check and add missing columns to organizations table
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='organizations'")
            if cursor.fetchone():
                cursor.execute("PRAGMA table_info(organizations)")
                org_columns = [column[1] for column in cursor.fetchall()]
                
                if 'status' not in org_columns:
                    print("Adding 'status' column to organizations table...")
                    cursor.execute('ALTER TABLE organizations ADD COLUMN status TEXT DEFAULT "active"')
                
                if 'location' not in org_columns:
                    print("Adding 'location' column to organizations table...")
                    cursor.execute('ALTER TABLE organizations ADD COLUMN location TEXT')
            
                if 'created_at' not in org_columns:
                    print("Adding 'created_at' column to organizations table...")
                    cursor.execute('ALTER TABLE organizations ADD COLUMN created_at TEXT DEFAULT CURRENT_TIMESTAMP')
            
            # Check and add missing columns to users table
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='users'")
            if cursor.fetchone():
                cursor.execute("PRAGMA table_info(users)")
                user_columns = [column[1] for column in cursor.fetchall()]
                
                if 'is_global_superadmin' not in user_columns:
                    print("Adding 'is_global_superadmin' column to users table...")
                    cursor.execute('ALTER TABLE users ADD COLUMN is_global_superadmin INTEGER DEFAULT 0')
                
                if 'is_superadmin' not in user_columns:
                    print("Adding 'is_superadmin' column to users table...")
                    cursor.execute('ALTER TABLE users ADD COLUMN is_superadmin INTEGER DEFAULT 0')
                
                if 'is_admin' not in user_columns:
                    print("Adding 'is_admin' column to users table...")
                    cursor.execute('ALTER TABLE users ADD COLUMN is_admin INTEGER DEFAULT 0')
            
            # Ensure Global System Administration organization exists
            cursor.execute('SELECT id FROM organizations WHERE id = 1')
            if not cursor.fetchone():
                print("Creating Global System Administration organization...")
                cursor.execute('''
                    INSERT INTO organizations (id, name, industry, status)
                    VALUES (1, 'Global System Administration', 'System Management', 'active')
                ''')
            else:
                # Update existing organization to have status
                cursor.execute('''
                    UPDATE organizations 
                    SET status = 'active' 
                    WHERE id = 1 AND (status IS NULL OR status = '')
                ''')
            
            # Ensure global admin user exists with proper permissions
            cursor.execute('SELECT id FROM users WHERE username = ? AND organization_id = 1', ('globaladmin',))
            if not cursor.fetchone():
                print("Creating global admin user...")
                password_hash = generate_password_hash('ChangeMe123!')
                cursor.execute('''
                    INSERT INTO users (username, email, password_hash, organization_id, is_admin, is_superadmin, is_global_superadmin)
                    VALUES (?, ?, ?, 1, 1, 1, 1)
                ''', ('globaladmin', 'admin@system.local', password_hash))
            else:
                # Update existing user permissions
                cursor.execute('''
                    UPDATE users 
                    SET is_admin = 1, is_superadmin = 1, is_global_superadmin = 1
                    WHERE username = ? AND organization_id = 1
                ''', ('globaladmin',))
            
            conn.commit()
            print("✅ Database schema fixed successfully!")
            
            return True
            
    except Exception as e:
        print(f"❌ Error fixing database schema: {e}")
        return False

# Also, update your login function to handle missing status column gracefully
def safe_login_query(username):
    """Safe login query that handles missing status column"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        # First try the full query with status
        try:
            cursor.execute('''
                SELECT u.id, u.username, u.email, u.password_hash, u.organization_id,
                       u.is_admin, u.is_superadmin, u.is_global_superadmin,
                       o.name as org_name, o.status as org_status
                FROM users u
                LEFT JOIN organizations o ON u.organization_id = o.id
                WHERE LOWER(u.username) = LOWER(?)
            ''', (username,))
            return cursor.fetchone()
        except sqlite3.OperationalError as e:
            if "no such column: o.status" in str(e):
                # Fallback query without status column
                print("⚠️  Database missing status column, using fallback query...")
                cursor.execute('''
                    SELECT u.id, u.username, u.email, u.password_hash, u.organization_id,
                           u.is_admin, u.is_superadmin, u.is_global_superadmin,
                           o.name as org_name, 'active' as org_status
                    FROM users u
                    LEFT JOIN organizations o ON u.organization_id = o.id
                    WHERE LOWER(u.username) = LOWER(?)
                ''', (username,))
                return cursor.fetchone()
            else:
                raise
    except Exception as e:
        print(f"Login query error: {e}")
        return None

##############################################################################



# ============================================================================
# INITIALIZATION AND MAIN
# ============================================================================

# Initialize Babel
babel = Babel()
babel.init_app(app)

# Start scheduler in background
scheduler_thread = threading.Thread(target=run_scheduler, daemon=True)
scheduler_thread.start()

# Replace the fix_database_schema function and the main initialization block at the bottom of your app.py

def fix_database_schema():
    """Fix missing columns in existing database - only if tables exist"""
    try:
        with sqlite3.connect(DATABASE, timeout=20.0) as conn:
            cursor = conn.cursor()
            
            print("🔧 Checking and fixing database schema...")
            
            # First check if any tables exist at all
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
            existing_tables = [row[0] for row in cursor.fetchall()]
            
            if not existing_tables:
                # Update existing global admin if it exists
                cursor.execute('SELECT id FROM users WHERE username = ?', ('globaladmin',))
                if cursor.fetchone():
                    print("Updating existing global admin user permissions...")
                    cursor.execute('''
                        UPDATE users 
                        SET is_admin = 1, is_superadmin = 1, is_global_superadmin = 1, organization_id = 1
                        WHERE username = ? 
                    ''', ('globaladmin',))
            
            # Fix organizations data if table exists
            if 'organizations' in existing_tables:
                cursor.execute('SELECT id FROM organizations WHERE id = 1')
                if not cursor.fetchone():
                    print("Creating Global System Administration organization...")
                    cursor.execute('''
                        INSERT INTO organizations (id, name, industry, status)
                        VALUES (1, 'Global System Administration', 'System Management', 'active')
                    ''')
                else:
                    # Update existing organization to have status
                    cursor.execute('''
                        UPDATE organizations 
                        SET status = 'active' 
                        WHERE id = 1 AND (status IS NULL OR status = '')
                    ''')
            
            conn.commit()
            print("✅ Database schema updated successfully!")
            return True
            
    except Exception as e:
        print(f"❌ Error fixing database schema: {e}")
        return False

def init_db_safely():
    """Initialize database with better error handling"""
    try:
        # First check if database file exists and has content
        db_exists = os.path.exists(DATABASE)
        
        if db_exists:
            # Check if it has tables
            with sqlite3.connect(DATABASE, timeout=20.0) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
                tables = cursor.fetchall()
                
                if tables:
                    print(f"📊 Found existing database with {len(tables)} tables")
                    # Try to fix schema for existing database
                    if not fix_database_schema():
                        print("⚠️  Schema fix failed, but continuing with initialization...")
                else:
                    print("📊 Empty database file found, initializing...")
        else:
            print("📊 No database file found, creating new database...")
        
        # Run full initialization
        init_db()
        return True
        
    except Exception as e:
        print(f"❌ Database initialization failed: {e}")
        return False
# =============================================================================
# Avatar and Migration Script for photo support
# ============================================================================

def migrate_database():
    """Add photo support to existing MemberSync database"""
    
    print("🔄 Starting database migration for photo support...")
    
    try:
        # Create backup of existing database
        if os.path.exists(DATABASE):
            backup_name = f"database_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
            import shutil
            shutil.copy2(DATABASE, backup_name)
            print(f"✅ Database backup created: {backup_name}")
        
        with sqlite3.connect(DATABASE, timeout=20.0) as conn:
            cursor = conn.cursor()
            
            # Check if members table exists
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='members'")
            if not cursor.fetchone():
                print("❌ Members table not found. Please run the main application first.")
                return False
            
            # Check current schema
            cursor.execute("PRAGMA table_info(members)")
            columns = [column[1] for column in cursor.fetchall()]
            print(f"📋 Current members table columns: {columns}")
            
            # Add photo_filename column if it doesn't exist
            if 'photo_filename' not in columns:
                print("➕ Adding photo_filename column to members table...")
                cursor.execute('ALTER TABLE members ADD COLUMN photo_filename TEXT')
                print("✅ photo_filename column added successfully")
            else:
                print("ℹ️  photo_filename column already exists")
            
            # Create upload directories
            upload_dirs = [
                'static/uploads',
                'static/uploads/photos',
                'static/images'
            ]
            
            for directory in upload_dirs:
                if not os.path.exists(directory):
                    os.makedirs(directory)
                    print(f"📁 Created directory: {directory}")
                else:
                    print(f"ℹ️  Directory already exists: {directory}")
            
            # Verify the migration
            cursor.execute("PRAGMA table_info(members)")
            new_columns = [column[1] for column in cursor.fetchall()]
            
            if 'photo_filename' in new_columns:
                print("✅ Migration completed successfully!")
                print(f"📋 Updated members table columns: {new_columns}")
                
                # Count existing members
                cursor.execute("SELECT COUNT(*) FROM members")
                member_count = cursor.fetchone()[0]
                print(f"👥 Found {member_count} existing members")
                
                if member_count > 0:
                    print("💡 Existing members can now upload photos by editing their profiles")
                
                return True
            else:
                print("❌ Migration failed - photo_filename column not found after addition")
                return False
                
    except sqlite3.Error as e:
        print(f"❌ Database error during migration: {e}")
        return False
    except Exception as e:
        print(f"❌ Unexpected error during migration: {e}")
        return False

def verify_migration():
    """Verify that the migration was successful"""
    
    print("\n🔍 Verifying migration...")
    
    try:
        with sqlite3.connect(DATABASE, timeout=10.0) as conn:
            cursor = conn.cursor()
            
            # Check if photo_filename column exists and is accessible
            cursor.execute("SELECT photo_filename FROM members LIMIT 1")
            print("✅ photo_filename column is accessible")
            
            # Check directory structure
            required_dirs = [
                'static/uploads/photos',
                'static/images'
            ]
            
            for directory in required_dirs:
                if os.path.exists(directory):
                    print(f"✅ Directory exists: {directory}")
                else:
                    print(f"❌ Directory missing: {directory}")
                    return False
            
            print("✅ Migration verification completed successfully!")
            return True
            
    except sqlite3.Error as e:
        print(f"❌ Verification failed - Database error: {e}")
        return False
    except Exception as e:
        print(f"❌ Verification failed - Error: {e}")
        return False

def create_sample_member_with_photo():
    """Create a sample member entry to test photo functionality"""
    
    print("\n👤 Creating sample member for testing...")
    
    try:
        with sqlite3.connect(DATABASE, timeout=10.0) as conn:
            cursor = conn.cursor()
            
            # Check if sample member already exists
            cursor.execute("SELECT COUNT(*) FROM members WHERE membership_id = 'SAMPLE-001'")
            if cursor.fetchone()[0] > 0:
                print("ℹ️  Sample member already exists")
                return True
            
            # Get organization ID (use 1 as default)
            cursor.execute("SELECT id FROM organizations ORDER BY id LIMIT 1")
            org_result = cursor.fetchone()
            org_id = org_result[0] if org_result else 1
            
            # Create sample member
            from datetime import datetime, timedelta
            expiration_date = (datetime.now() + timedelta(days=365)).strftime('%Y-%m-%d')
            
            cursor.execute('''
                INSERT INTO members (
                    membership_id, name, email, phone, membership_type, 
                    created_at, expiration_date, status, organization_id, 
                    payment_status, photo_filename
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                'SAMPLE-001',
                'Sample Member',
                'sample@example.com',
                '+1-555-0123',
                'Gold',
                datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                expiration_date,
                'active',
                org_id,
                'Paid',
                None  # No photo initially
            ))
            
            conn.commit()
            print("✅ Sample member created successfully!")
            print("📝 Member ID: SAMPLE-001")
            print("💡 You can now test photo upload by editing this member's profile")
            return True
            
    except sqlite3.Error as e:
        print(f"❌ Error creating sample member: {e}")
        return False
    except Exception as e:
        print(f"❌ Unexpected error: {e}")
        return False

def show_migration_summary():
    """Show a summary of what was accomplished"""
    
    print("\n" + "="*60)
    print("📊 MIGRATION SUMMARY")
    print("="*60)
    print("✅ Added photo_filename column to members table")
    print("✅ Created necessary upload directories")
    print("✅ Database backup created (if database existed)")
    print("\n📁 Directory Structure:")
    print("   static/uploads/photos/     - Member photo storage")
    print("   static/images/            - Default avatar images")
    print("\n🔧 Next Steps:")
    print("1. Run the create_default_avatar.py script")
    print("2. Restart your MemberSync application")
    print("3. Test photo upload by editing a member profile")
    print("4. Scan QR codes to see photos in verification")
    print("\n💡 New Features Available:")
    print("• Photo upload during member registration")
    print("• Photo management in member edit form")
    print("• Photo display in digital membership cards")
    print("• Photo verification when scanning QR codes")
    print("• Email digital cards with member photos")
    print("="*60)

if __name__ == "__main__":
    print("🚀 MemberSync Photo Support Migration")
    print("="*50)
    
    # Run migration
    if migrate_database():
        # Verify migration
        if verify_migration():
            # Create sample member
            create_sample_member_with_photo()
            # Show summary
            show_migration_summary()
            print("\n🎉 Migration completed successfully!")
            print("💡 You can now restart your MemberSync application to use photo features.")
        else:
            print("\n❌ Migration verification failed. Please check the errors above.")
    else:
        print("\n❌ Migration failed. Please check the errors above.")
        print("💡 Your original database is safe - a backup was created.")


from PIL import Image, ImageDraw, ImageFont


def create_default_avatar():
    """Create a default avatar image for members without photos"""
    
    # Create static/images directory if it doesn't exist
    os.makedirs('static/images', exist_ok=True)
    
    # Create a 300x400 image with a gradient background
    img = Image.new('RGB', (300, 400), color='white')
    draw = ImageDraw.Draw(img)
    
    # Create gradient background
    for y in range(400):
        # Create a blue gradient
        color_value = int(255 - (y / 400) * 50)  # From light blue to darker blue
        color = (102, 126, 234, color_value)  # Blue gradient
        draw.line([(0, y), (300, y)], fill=(102, 126, 234))
    
    # Create a circle for the avatar
    circle_center = (150, 150)
    circle_radius = 80
    
    # Draw circle background
    draw.ellipse([
        circle_center[0] - circle_radius,
        circle_center[1] - circle_radius,
        circle_center[0] + circle_radius,
        circle_center[1] + circle_radius
    ], fill='white', outline=(102, 126, 234), width=3)
    
    # Draw a simple user icon
    # Head (smaller circle)
    head_radius = 25
    head_center = (150, 130)
    draw.ellipse([
        head_center[0] - head_radius,
        head_center[1] - head_radius,
        head_center[0] + head_radius,
        head_center[1] + head_radius
    ], fill=(102, 126, 234))
    
    # Body (arc)
    body_radius = 40
    body_center = (150, 200)
    draw.ellipse([
        body_center[0] - body_radius,
        body_center[1] - body_radius,
        body_center[0] + body_radius,
        body_center[1] + body_radius
    ], fill=(102, 126, 234))
    
    # Add text
    try:
        # Try to use a nice font
        font = ImageFont.truetype("arial.ttf", 24)
    except:
        # Fallback to default font
        font = ImageFont.load_default()
    
    text = "NO PHOTO"
    text_bbox = draw.textbbox((0, 0), text, font=font)
    text_width = text_bbox[2] - text_bbox[0]
    text_height = text_bbox[3] - text_bbox[1]
    text_x = (300 - text_width) // 2
    text_y = 300
    
    draw.text((text_x, text_y), text, fill=(102, 126, 234), font=font)
    
    # Add smaller text
    try:
        small_font = ImageFont.truetype("arial.ttf", 16)
    except:
        small_font = ImageFont.load_default()
    
    small_text = "Upload photo in member profile"
    small_bbox = draw.textbbox((0, 0), small_text, font=small_font)
    small_width = small_bbox[2] - small_bbox[0]
    small_x = (300 - small_width) // 2
    small_y = 340
    
    draw.text((small_x, small_y), small_text, fill=(150, 150, 150), font=small_font)
    
    # Save the image
    img.save('static/images/default-avatar.png', 'PNG')
    print("✅ Default avatar created at static/images/default-avatar.png")

if __name__ == "__main__":
    create_default_avatar()

# ========================================================================
def add_password_reset_table():
    """Add password reset tokens table to existing database"""
    try:
        with sqlite3.connect(DATABASE, timeout=20.0) as conn:
            cursor = conn.cursor()

            # Create password reset tokens table
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS password_reset_tokens (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    email TEXT NOT NULL,
                    token TEXT UNIQUE NOT NULL,
                    expires_at TEXT NOT NULL,
                    used INTEGER DEFAULT 0,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                )
            ''')

            conn.commit()
            print("✅ Password reset tokens table created successfully!")
            return True

    except Exception as e:
        print(f"❌ Error creating password reset tokens table: {e}")
        return False

# Add these helper functions after your existing utility functions

def generate_reset_token():
    """Generate a secure random token for password reset"""
    return secrets.token_urlsafe(32)

def create_reset_token(user_id, email):
    """Create a password reset token for a user"""
    try:
        db = get_db()
        cursor = db.cursor()

        # Generate token and expiration (24 hours from now)
        token = generate_reset_token()
        expires_at = (datetime.now() + timedelta(hours=24)).strftime('%Y-%m-%d %H:%M:%S')

        # Invalidate any existing tokens for this user
        cursor.execute('''
            UPDATE password_reset_tokens
            SET used = 1
            WHERE user_id = ? AND used = 0
        ''', (user_id,))

        # Create new token
        cursor.execute('''
            INSERT INTO password_reset_tokens (user_id, email, token, expires_at)
            VALUES (?, ?, ?, ?)
        ''', (user_id, email, token, expires_at))

        db.commit()
        return token

    except Exception as e:
        print(f"Error creating reset token: {e}")
        return None

def validate_reset_token(token):
    """Validate a password reset token"""
    try:
        db = get_db()
        cursor = db.cursor()

        cursor.execute('''
            SELECT user_id, email, expires_at, used
            FROM password_reset_tokens
            WHERE token = ?
        ''', (token,))

        result = cursor.fetchone()
        if not result:
            return None, "Invalid reset token"

        user_id, email, expires_at, used = result

        if used:
            return None, "Reset token has already been used"

        # Check if token has expired
        expires_datetime = datetime.strptime(expires_at, '%Y-%m-%d %H:%M:%S')
        if datetime.now() > expires_datetime:
            return None, "Reset token has expired"

        return {
            'user_id': user_id,
            'email': email
        }, None

    except Exception as e:
        print(f"Error validating reset token: {e}")
        return None, "Error validating token"

def mark_token_as_used(token):
    """Mark a reset token as used"""
    try:
        db = get_db()
        cursor = db.cursor()

        cursor.execute('''
            UPDATE password_reset_tokens
            SET used = 1
            WHERE token = ?
        ''', (token,))

        db.commit()
        return True

    except Exception as e:
        print(f"Error marking token as used: {e}")
        return False

def send_password_reset_email(email, token, username):
    """Send password reset email"""
    try:
        reset_link = f"http://localhost:5000/reset-password/{token}"

        html_content = f"""
        <!DOCTYPE html>
        <html>
        <head>
            <meta charset="UTF-8">
            <style>
                body {{
                    font-family: Arial, sans-serif;
                    line-height: 1.6;
                    color: #333;
                    max-width: 600px;
                    margin: 0 auto;
                    padding: 20px;
                }}
                .header {{
                    background: linear-gradient(135deg, #007bff 0%, #0056b3 100%);
                    color: white;
                    padding: 30px 20px;
                    text-align: center;
                    border-radius: 10px 10px 0 0;
                }}
                .content {{
                    background: #f8f9fa;
                    padding: 30px 20px;
                    border-radius: 0 0 10px 10px;
                }}
                .reset-button {{
                    display: inline-block;
                    background: linear-gradient(135deg, #28a745 0%, #20c997 100%);
                    color: white;
                    padding: 15px 30px;
                    text-decoration: none;
                    border-radius: 25px;
                    margin: 20px 0;
                    font-weight: bold;
                }}
                .warning-box {{
                    background: #fff3cd;
                    border: 1px solid #ffeaa7;
                    padding: 15px;
                    border-radius: 5px;
                    margin: 20px 0;
                }}
                .footer {{
                    text-align: center;
                    margin-top: 30px;
                    color: #666;
                    font-size: 14px;
                }}
            </style>
        </head>
        <body>
            <div class="header">
                <h1>🔐 Password Reset Request</h1>
                <p>MemberSync Account Recovery</p>
            </div>

            <div class="content">
                <h2>Hello {username}!</h2>

                <p>We received a request to reset the password for your MemberSync account associated with this email address.</p>

                <div style="text-align: center;">
                    <a href="{reset_link}" class="reset-button">
                        🔑 Reset My Password
                    </a>
                </div>

                <p>If the button doesn't work, you can copy and paste this link into your browser:</p>
                <p style="background: white; padding: 10px; border-radius: 5px; word-break: break-all;">
                    <strong>{reset_link}</strong>
                </p>

                <div class="warning-box">
                    <h4>⚠️ Important Security Information:</h4>
                    <ul>
                        <li>This link will expire in <strong>24 hours</strong></li>
                        <li>The link can only be used <strong>once</strong></li>
                        <li>If you didn't request this reset, please ignore this email</li>
                        <li>Your password will remain unchanged until you complete the reset process</li>
                    </ul>
                </div>

                <h3>Need Help?</h3>
                <p>If you're having trouble with the password reset process, please contact your system administrator.</p>
            </div>

            <div class="footer">
                <p>This email was sent from MemberSync Password Recovery System</p>
                <p>If you didn't request this password reset, please ignore this email</p>
                <p><em>© 2024 MemberSync - Secure Membership Management</em></p>
            </div>
        </body>
        </html>
        """

        return send_email_notification(
            email,
            "🔐 MemberSync Password Reset Request",
            html_content
        )

    except Exception as e:
        print(f"Error sending password reset email: {e}")
        return False

# Add these routes after your existing authentication routes

@app.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    """Handle forgot password requests"""
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()

        if not email:
            flash('Please enter your email address.', 'danger')
            return render_template('forgot_password.html')

        if '@' not in email:
            flash('Please enter a valid email address.', 'danger')
            return render_template('forgot_password.html')

        try:
            db = get_db()
            cursor = db.cursor()

            # Find user by email
            cursor.execute('''
                SELECT id, username, email, organization_id
                FROM users
                WHERE LOWER(email) = LOWER(?)
            ''', (email,))

            user = cursor.fetchone()

            if user:
                user_id, username, user_email, org_id = user

                # Check if organization is active (except for global superadmin)
                if org_id != 1:  # Not global admin
                    cursor.execute('SELECT status FROM organizations WHERE id = ?', (org_id,))
                    org_result = cursor.fetchone()
                    if not org_result or org_result[0] != 'active':
                        flash('Your organization account is currently inactive. Please contact support.', 'danger')
                        return render_template('forgot_password.html')

                # Generate reset token
                token = create_reset_token(user_id, user_email)

                if token:
                    # Send reset email
                    if send_password_reset_email(user_email, token, username):
                        flash('Password reset instructions have been sent to your email address. Please check your inbox and spam folder.', 'success')
                        return redirect(url_for('login'))
                    else:
                        flash('Error sending reset email. Please try again or contact support.', 'danger')
                else:
                    flash('Error generating reset token. Please try again.', 'danger')
            else:
                # Don't reveal whether email exists - security best practice
                flash('If an account with that email exists, password reset instructions have been sent.', 'info')
                return redirect(url_for('login'))

        except Exception as e:
            print(f"Error in forgot password: {e}")
            flash('An error occurred while processing your request. Please try again.', 'danger')

    return render_template('forgot_password.html')

@app.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    """Handle password reset with token"""
    # Validate token
    token_data, error = validate_reset_token(token)

    if error:
        flash(f'Password reset failed: {error}', 'danger')
        return redirect(url_for('forgot_password'))

    if request.method == 'POST':
        new_password = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')

        # Validation
        if not new_password:
            flash('Please enter a new password.', 'danger')
            return render_template('reset_password.html', token=token, email=token_data['email'])

        if len(new_password) < 6:
            flash('Password must be at least 6 characters long.', 'danger')
            return render_template('reset_password.html', token=token, email=token_data['email'])

        if new_password != confirm_password:
            flash('Passwords do not match.', 'danger')
            return render_template('reset_password.html', token=token, email=token_data['email'])

        try:
            db = get_db()
            cursor = db.cursor()

            # Update user password
            new_password_hash = generate_password_hash(new_password)
            cursor.execute('''
                UPDATE users
                SET password_hash = ?
                WHERE id = ?
            ''', (new_password_hash, token_data['user_id']))

            # Mark token as used
            mark_token_as_used(token)

            db.commit()

            # Send confirmation email
            cursor.execute('SELECT username FROM users WHERE id = ?', (token_data['user_id'],))
            username = cursor.fetchone()[0]

            send_password_change_confirmation(token_data['email'], username)

            flash('Your password has been reset successfully! You can now log in with your new password.', 'success')
            return redirect(url_for('login'))

        except Exception as e:
            print(f"Error resetting password: {e}")
            flash('An error occurred while resetting your password. Please try again.', 'danger')

    return render_template('reset_password.html', token=token, email=token_data['email'])

def send_password_change_confirmation(email, username):
    """Send confirmation email after password change"""
    try:
        html_content = f"""
        <!DOCTYPE html>
        <html>
        <head>
            <meta charset="UTF-8">
            <style>
                body {{
                    font-family: Arial, sans-serif;
                    line-height: 1.6;
                    color: #333;
                    max-width: 600px;
                    margin: 0 auto;
                    padding: 20px;
                }}
                .header {{
                    background: linear-gradient(135deg, #28a745 0%, #20c997 100%);
                    color: white;
                    padding: 30px 20px;
                    text-align: center;
                    border-radius: 10px 10px 0 0;
                }}
                .content {{
                    background: #f8f9fa;
                    padding: 30px 20px;
                    border-radius: 0 0 10px 10px;
                }}
                .success-box {{
                    background: #d4edda;
                    border: 1px solid #c3e6cb;
                    padding: 15px;
                    border-radius: 5px;
                    margin: 20px 0;
                }}
                .footer {{
                    text-align: center;
                    margin-top: 30px;
                    color: #666;
                    font-size: 14px;
                }}
            </style>
        </head>
        <body>
            <div class="header">
                <h1>✅ Password Successfully Changed</h1>
                <p>MemberSync Security Notification</p>
            </div>

            <div class="content">
                <h2>Hello {username}!</h2>

                <div class="success-box">
                    <h4>🔐 Your password has been successfully changed</h4>
                    <p><strong>Time:</strong> {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</p>
                    <p><strong>Account:</strong> {email}</p>
                </div>

                <p>Your MemberSync account password has been successfully updated. You can now log in using your new password.</p>

                <h3>Security Tips:</h3>
                <ul>
                    <li>Keep your password secure and don't share it with anyone</li>
                    <li>Use a unique password that you don't use for other accounts</li>
                    <li>Consider using a password manager</li>
                    <li>If you notice any suspicious activity, contact support immediately</li>
                </ul>

                <h3>Didn't change your password?</h3>
                <p>If you did not request this password change, please contact your system administrator immediately as your account may have been compromised.</p>
            </div>

            <div class="footer">
                <p>This email was sent from MemberSync Security System</p>
                <p><em>© 2024 MemberSync - Secure Membership Management</em></p>
            </div>
        </body>
        </html>
        """

        return send_email_notification(
            email,
            "✅ MemberSync Password Changed Successfully",
            html_content
        )

    except Exception as e:
        print(f"Error sending password change confirmation: {e}")
        return False

# Update your existing init_db() function to include the password reset table
# Add this line in your init_db() function after creating other tables:
# add_password_reset_table()

# Update your main block to ensure the password reset table exists
def ensure_password_reset_table():
    """Ensure password reset table exists in existing database"""
    try:
        with sqlite3.connect(DATABASE, timeout=20.0) as conn:
            cursor = conn.cursor()

            # Check if password_reset_tokens table exists
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='password_reset_tokens'")
            if not cursor.fetchone():
                print("Creating password_reset_tokens table...")
                add_password_reset_table()
                return True
            else:
                print("✅ Password reset tokens table already exists")
                return True

    except Exception as e:
        print(f"❌ Error checking password reset table: {e}")
        return False

#=================================================================================================
#=================================================================================================

# PREPAID CARD UTILITY FUNCTIONS
# ===============================================================================================

def get_prepaid_balance(membership_id, organization_id):
    """Get current prepaid balance for a member"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        cursor.execute('''
            SELECT current_balance, total_recharged, total_spent, total_bonus_earned
            FROM prepaid_balances
            WHERE membership_id = ? AND organization_id = ?
        ''', (membership_id, organization_id))
        
        result = cursor.fetchone()
        if result:
            return {
                'current_balance': result[0],
                'total_recharged': result[1],
                'total_spent': result[2],
                'total_bonus_earned': result[3]
            }
        else:
            # Create initial balance record
            cursor.execute('''
                INSERT INTO prepaid_balances (membership_id, organization_id, current_balance)
                VALUES (?, ?, 0.0)
            ''', (membership_id, organization_id))
            db.commit()
            
            return {
                'current_balance': 0.0,
                'total_recharged': 0.0,
                'total_spent': 0.0,
                'total_bonus_earned': 0.0
            }
            
    except Exception as e:
        print(f"Error getting prepaid balance: {e}")
        return None

def calculate_bonus(amount, organization_id):
    """Calculate bonus amount based on organization's bonus tiers"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        cursor.execute('''
            SELECT bonus_percentage, tier_name
            FROM prepaid_bonus_tiers
            WHERE organization_id = ? 
              AND is_active = 1
              AND min_amount <= ?
              AND (max_amount IS NULL OR max_amount >= ?)
            ORDER BY min_amount DESC
            LIMIT 1
        ''', (organization_id, amount, amount))
        
        result = cursor.fetchone()
        if result:
            bonus_percentage, tier_name = result
            bonus_amount = amount * (bonus_percentage / 100)
            return bonus_amount, bonus_percentage, tier_name
        else:
            # Default: no bonus
            return 0.0, 0.0, "No Bonus"
            
    except Exception as e:
        print(f"Error calculating bonus: {e}")
        return 0.0, 0.0, "Error"

def recharge_prepaid_card(membership_id, organization_id, amount, admin_user_id, description="", override_bonus=None):
    """Recharge a member's prepaid card with bonus calculation"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        # Get current balance
        balance_info = get_prepaid_balance(membership_id, organization_id)
        if balance_info is None:
            return False, "Error getting current balance"
        
        current_balance = balance_info['current_balance']
        
        # Calculate bonus
        if override_bonus is not None:
            bonus_amount = override_bonus
            bonus_percentage = (override_bonus / amount * 100) if amount > 0 else 0
            tier_name = "Custom Bonus"
        else:
            bonus_amount, bonus_percentage, tier_name = calculate_bonus(amount, organization_id)
        
        # Calculate new balance
        total_credit = amount + bonus_amount
        new_balance = current_balance + total_credit
        
        # Start transaction
        cursor.execute('BEGIN TRANSACTION')
        
        try:
            # Record recharge transaction
            cursor.execute('''
                INSERT INTO prepaid_transactions 
                (membership_id, organization_id, transaction_type, amount, bonus_amount, 
                 bonus_percentage, balance_before, balance_after, description, admin_user_id)
                VALUES (?, ?, 'recharge', ?, ?, ?, ?, ?, ?, ?)
            ''', (membership_id, organization_id, amount, bonus_amount, bonus_percentage,
                  current_balance, new_balance, description, admin_user_id))
            
            # Record bonus transaction if applicable
            if bonus_amount > 0:
                cursor.execute('''
                    INSERT INTO prepaid_transactions 
                    (membership_id, organization_id, transaction_type, amount, bonus_amount, 
                     bonus_percentage, balance_before, balance_after, description, admin_user_id)
                    VALUES (?, ?, 'bonus', ?, ?, ?, ?, ?, ?, ?)
                ''', (membership_id, organization_id, bonus_amount, bonus_amount, bonus_percentage,
                      current_balance + amount, new_balance, f"{tier_name} ({bonus_percentage}%)", admin_user_id))
            
            # Update balance
            cursor.execute('''
                UPDATE prepaid_balances 
                SET current_balance = ?,
                    total_recharged = total_recharged + ?,
                    total_bonus_earned = total_bonus_earned + ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE membership_id = ? AND organization_id = ?
            ''', (new_balance, amount, bonus_amount, membership_id, organization_id))
            
            cursor.execute('COMMIT')
            
            # Send notification
            send_recharge_notification(membership_id, organization_id, amount, bonus_amount, new_balance, tier_name)
            
            return True, {
                'amount': amount,
                'bonus_amount': bonus_amount,
                'bonus_percentage': bonus_percentage,
                'tier_name': tier_name,
                'new_balance': new_balance,
                'total_credit': total_credit
            }
            
        except Exception as e:
            cursor.execute('ROLLBACK')
            print(f"Transaction error: {e}")
            return False, f"Transaction failed: {e}"
            
    except Exception as e:
        print(f"Error recharging prepaid card: {e}")
        return False, f"Recharge failed: {e}"

def use_prepaid_balance(membership_id, organization_id, amount, admin_user_id, description="Service payment"):
    """Use prepaid balance for a service/payment"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        # Get current balance
        balance_info = get_prepaid_balance(membership_id, organization_id)
        if balance_info is None:
            return False, "Error getting current balance"
        
        current_balance = balance_info['current_balance']
        
        # Check if sufficient balance
        if current_balance < amount:
            return False, f"Insufficient balance. Current: {get_currency_symbol()}{current_balance:.2f}, Required: {get_currency_symbol()}{amount:.2f}"
        
        new_balance = current_balance - amount
        
        # Start transaction
        cursor.execute('BEGIN TRANSACTION')
        
        try:
            # Record usage transaction
            cursor.execute('''
                INSERT INTO prepaid_transactions 
                (membership_id, organization_id, transaction_type, amount, bonus_amount, 
                 bonus_percentage, balance_before, balance_after, description, admin_user_id)
                VALUES (?, ?, 'usage', ?, 0.0, 0.0, ?, ?, ?, ?)
            ''', (membership_id, organization_id, amount, current_balance, new_balance, description, admin_user_id))
            
            # Update balance
            cursor.execute('''
                UPDATE prepaid_balances 
                SET current_balance = ?,
                    total_spent = total_spent + ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE membership_id = ? AND organization_id = ?
            ''', (new_balance, amount, membership_id, organization_id))
            
            cursor.execute('COMMIT')
            
            # Send notification
            send_usage_notification(membership_id, organization_id, amount, new_balance, description)
            
            return True, {
                'amount_used': amount,
                'new_balance': new_balance,
                'description': description
            }
            
        except Exception as e:
            cursor.execute('ROLLBACK')
            print(f"Usage transaction error: {e}")
            return False, f"Usage failed: {e}"
            
    except Exception as e:
        print(f"Error using prepaid balance: {e}")
        return False, f"Usage failed: {e}"

# ============================================================================
# NOTIFICATION FUNCTIONS
# ============================================================================

def send_recharge_notification(membership_id, organization_id, amount, bonus_amount, new_balance, tier_name):
    """Send notification after prepaid card recharge"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        # Get member details
        cursor.execute('''
            SELECT name, email, phone FROM members 
            WHERE membership_id = ? AND organization_id = ?
        ''', (membership_id, organization_id))
        
        member = cursor.fetchone()
        if not member:
            return False
        
        name, email, phone = member
        currency = get_currency_symbol()
        
        # Create message
        if bonus_amount > 0:
            message = f"Hello {name}, your prepaid card has been recharged with {currency}{amount:.2f} (+{currency}{bonus_amount:.2f} {tier_name} bonus). New balance: {currency}{new_balance:.2f}. - MemberSync"
        else:
            message = f"Hello {name}, your prepaid card has been recharged with {currency}{amount:.2f}. New balance: {currency}{new_balance:.2f}. - MemberSync"
        
        # Send SMS if phone number available
        if phone and validate_phone_number(phone):
            send_sms_notification(format_cameroon_phone(phone), message)
        
        # Send email if email available
        if email:
            email_subject = "💳 Prepaid Card Recharged - MemberSync"
            email_html = f"""
            <html>
            <body style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto;">
                <div style="background: linear-gradient(135deg, #28a745 0%, #20c997 100%); color: white; padding: 20px; text-align: center;">
                    <h2>💳 Prepaid Card Recharged</h2>
                </div>
                <div style="padding: 20px; background: #f8f9fa;">
                    <h3>Hello {name}!</h3>
                    <p>Your prepaid card has been successfully recharged.</p>
                    
                    <div style="background: white; padding: 15px; border-radius: 5px; margin: 20px 0;">
                        <h4>Recharge Details:</h4>
                        <ul>
                            <li><strong>Recharge Amount:</strong> {currency}{amount:.2f}</li>
                            {f'<li><strong>Bonus Amount:</strong> {currency}{bonus_amount:.2f} ({tier_name})</li>' if bonus_amount > 0 else ''}
                            <li><strong>Total Credit:</strong> {currency}{amount + bonus_amount:.2f}</li>
                            <li><strong>New Balance:</strong> {currency}{new_balance:.2f}</li>
                        </ul>
                    </div>
                    
                    <p>You can now use your prepaid balance for services and payments.</p>
                    <p>Thank you for using MemberSync!</p>
                </div>
            </body>
            </html>
            """
            send_email_notification(email, email_subject, email_html)
        
        # Log notification
        cursor.execute('''
            INSERT INTO notifications (membership_id, organization_id, type, message, sent_at)
            VALUES (?, ?, ?, ?, ?)
        ''', (membership_id, organization_id, 'prepaid_recharge', message, 
              datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
        
        db.commit()
        return True
        
    except Exception as e:
        print(f"Error sending recharge notification: {e}")
        return False

def send_usage_notification(membership_id, organization_id, amount, new_balance, description):
    """Send notification after prepaid balance usage"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        # Get member details
        cursor.execute('''
            SELECT name, email, phone FROM members 
            WHERE membership_id = ? AND organization_id = ?
        ''', (membership_id, organization_id))
        
        member = cursor.fetchone()
        if not member:
            return False
        
        name, email, phone = member
        currency = get_currency_symbol()
        
        # Create message
        message = f"Hello {name}, {currency}{amount:.2f} has been deducted from your prepaid card for {description}. Remaining balance: {currency}{new_balance:.2f}. - MemberSync"
        
        # Send SMS if phone number available
        if phone and validate_phone_number(phone):
            send_sms_notification(format_cameroon_phone(phone), message)
        
        # Send email if email available
        if email:
            email_subject = "💳 Prepaid Card Used - MemberSync"
            email_html = f"""
            <html>
            <body style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto;">
                <div style="background: linear-gradient(135deg, #007bff 0%, #0056b3 100%); color: white; padding: 20px; text-align: center;">
                    <h2>💳 Prepaid Card Transaction</h2>
                </div>
                <div style="padding: 20px; background: #f8f9fa;">
                    <h3>Hello {name}!</h3>
                    <p>Your prepaid card has been used for a transaction.</p>
                    
                    <div style="background: white; padding: 15px; border-radius: 5px; margin: 20px 0;">
                        <h4>Transaction Details:</h4>
                        <ul>
                            <li><strong>Amount Used:</strong> {currency}{amount:.2f}</li>
                            <li><strong>Description:</strong> {description}</li>
                            <li><strong>Remaining Balance:</strong> {currency}{new_balance:.2f}</li>
                        </ul>
                    </div>
                    
                    <p>Thank you for using MemberSync!</p>
                </div>
            </body>
            </html>
            """
            send_email_notification(email, email_subject, email_html)
        
        # Log notification
        cursor.execute('''
            INSERT INTO notifications (membership_id, organization_id, type, message, sent_at)
            VALUES (?, ?, ?, ?, ?)
        ''', (membership_id, organization_id, 'prepaid_usage', message, 
              datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
        
        db.commit()
        return True
        
    except Exception as e:
        print(f"Error sending usage notification: {e}")
        return False

# ============================================================================
# BONUS TIER MANAGEMENT FUNCTIONS
# ============================================================================

def create_default_bonus_tiers(organization_id):
    """Create default bonus tiers for an organization"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        default_tiers = [
            ("Bronze", 0, 9999.99, 0),      # 0% bonus for amounts under 10K
            ("Silver", 10000, 49999.99, 5),  # 5% bonus for 10K-50K
            ("Gold", 50000, 99999.99, 10),   # 10% bonus for 50K-100K
            ("Platinum", 100000, None, 20)   # 20% bonus for 100K+
        ]
        
        for tier_name, min_amount, max_amount, bonus_percentage in default_tiers:
            cursor.execute('''
                INSERT INTO prepaid_bonus_tiers 
                (organization_id, tier_name, min_amount, max_amount, bonus_percentage)
                VALUES (?, ?, ?, ?, ?)
            ''', (organization_id, tier_name, min_amount, max_amount, bonus_percentage))
        
        db.commit()
        return True
        
    except Exception as e:
        print(f"Error creating default bonus tiers: {e}")
        return False

def get_bonus_tiers(organization_id):
    """Get all bonus tiers for an organization"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        cursor.execute('''
            SELECT id, tier_name, min_amount, max_amount, bonus_percentage, is_active
            FROM prepaid_bonus_tiers
            WHERE organization_id = ?
            ORDER BY min_amount
        ''', (organization_id,))
        
        return cursor.fetchall()
        
    except Exception as e:
        print(f"Error getting bonus tiers: {e}")
        return []

# ============================================================================
# PREPAID CARD ROUTES
# ============================================================================

@app.route('/prepaid_card/<membership_id>')
@require_login
@require_member_access
def prepaid_card_management(membership_id):
    """Prepaid card management page for a member"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        # Get organization_id - use member data for global admins, session for org admins
        if is_global_superadmin():
            # Global admin: get organization_id from member data
            cursor.execute('SELECT organization_id FROM members WHERE membership_id = ?', (membership_id,))
            member_result = cursor.fetchone()
            if not member_result:
                flash('Member not found.', 'danger')
                return redirect(url_for('members'))
            org_id = member_result[0]
        else:
            # Org admin: use session organization_id
            org_id = session.get('organization_id')
            if not org_id:
                flash('Organization not found.', 'danger')
                return redirect(url_for('members'))
        
        # Get member details
        cursor.execute('''
            SELECT name, email, phone, membership_type FROM members 
            WHERE membership_id = ? AND organization_id = ?
        ''', (membership_id, org_id))
        
        member = cursor.fetchone()
        if not member:
            flash('Member not found.', 'danger')
            return redirect(url_for('members'))
        
        # Get prepaid balance
        balance_info = get_prepaid_balance(membership_id, org_id)
        
        # Get transaction history
        cursor.execute('''
            SELECT transaction_type, amount, bonus_amount, bonus_percentage,
                   balance_before, balance_after, description, transaction_date
            FROM prepaid_transactions
            WHERE membership_id = ? AND organization_id = ?
            ORDER BY transaction_date DESC
            LIMIT 20
        ''', (membership_id, org_id))
        
        transactions = cursor.fetchall()
        
        # Get bonus tiers
        bonus_tiers = get_bonus_tiers(org_id)
        
        return render_template('prepaid_card_management.html',
                             member=member,
                             membership_id=membership_id,
                             balance_info=balance_info,
                             transactions=transactions,
                             bonus_tiers=bonus_tiers)
        
    except Exception as e:
        flash(f'Error loading prepaid card: {e}', 'danger')
        return redirect(url_for('members'))

@app.route('/prepaid_recharge/<membership_id>', methods=['POST'])
@require_login
@require_member_access
def prepaid_recharge(membership_id):
    """Process prepaid card recharge"""
    try:
        amount = float(request.form.get('amount', 0))
        description = request.form.get('description', 'Prepaid card recharge')
        override_bonus = request.form.get('override_bonus', '').strip()
        
        if amount <= 0:
            flash('Invalid recharge amount.', 'danger')
            return redirect(url_for('prepaid_card_management', membership_id=membership_id))
        
        # Get organization_id - use member data for global admins, session for org admins
        if is_global_superadmin():
            # Global admin: get organization_id from member data
            db = get_db()
            cursor = db.cursor()
            cursor.execute('SELECT organization_id FROM members WHERE membership_id = ?', (membership_id,))
            member_result = cursor.fetchone()
            if not member_result:
                flash('Member not found.', 'danger')
                return redirect(url_for('members'))
            org_id = member_result[0]
        else:
            # Org admin: use session organization_id
            org_id = session.get('organization_id')
            if not org_id:
                flash('Organization not found.', 'danger')
                return redirect(url_for('members'))
        
        admin_user_id = session.get('user_id')
        
        # Handle override bonus
        override_bonus_amount = None
        if override_bonus:
            try:
                override_bonus_amount = float(override_bonus)
            except ValueError:
                flash('Invalid override bonus amount.', 'warning')
        
        # Process recharge
        success, result = recharge_prepaid_card(
            membership_id, org_id, amount, admin_user_id, 
            description, override_bonus_amount
        )
        
        if success:
            flash(f'✅ Prepaid card recharged successfully! Amount: {get_currency_symbol()}{result["amount"]:.2f}, Bonus: {get_currency_symbol()}{result["bonus_amount"]:.2f}, New Balance: {get_currency_symbol()}{result["new_balance"]:.2f}', 'success')
        else:
            flash(f'❌ Recharge failed: {result}', 'danger')
        
    except ValueError:
        flash('Invalid amount entered.', 'danger')
    except Exception as e:
        flash(f'Error processing recharge: {e}', 'danger')
    
    return redirect(url_for('prepaid_card_management', membership_id=membership_id))

@app.route('/prepaid_usage/<membership_id>', methods=['POST'])
@require_login
@require_member_access
def prepaid_usage(membership_id):
    """Process prepaid balance usage"""
    try:
        amount = float(request.form.get('amount', 0))
        description = request.form.get('description', 'Service payment')
        
        if amount <= 0:
            flash('Invalid usage amount.', 'danger')
            return redirect(url_for('prepaid_card_management', membership_id=membership_id))
        
        # Get organization_id - use member data for global admins, session for org admins
        if is_global_superadmin():
            # Global admin: get organization_id from member data
            db = get_db()
            cursor = db.cursor()
            cursor.execute('SELECT organization_id FROM members WHERE membership_id = ?', (membership_id,))
            member_result = cursor.fetchone()
            if not member_result:
                flash('Member not found.', 'danger')
                return redirect(url_for('members'))
            org_id = member_result[0]
        else:
            # Org admin: use session organization_id
            org_id = session.get('organization_id')
            if not org_id:
                flash('Organization not found.', 'danger')
                return redirect(url_for('members'))
        
        admin_user_id = session.get('user_id')
        
        # Process usage
        success, result = use_prepaid_balance(
            membership_id, org_id, amount, admin_user_id, description
        )
        
        if success:
            flash(f'✅ Prepaid balance used successfully! Amount: {get_currency_symbol()}{result["amount_used"]:.2f}, Remaining: {get_currency_symbol()}{result["new_balance"]:.2f}', 'success')
        else:
            flash(f'❌ Usage failed: {result}', 'danger')
        
    except ValueError:
        flash('Invalid amount entered.', 'danger')
    except Exception as e:
        flash(f'Error processing usage: {e}', 'danger')
    
    return redirect(url_for('prepaid_card_management', membership_id=membership_id))

@app.route('/prepaid_bonus_tiers')
@require_login
@require_superadmin
def manage_bonus_tiers():
    """Manage bonus tiers for the organization"""
    org_id = session.get('organization_id')
    bonus_tiers = get_bonus_tiers(org_id)
    
    return render_template('manage_bonus_tiers.html', bonus_tiers=bonus_tiers)

@app.route('/create_bonus_tier', methods=['POST'])
@require_login
@require_superadmin
def create_bonus_tier():
    """Create a new bonus tier"""
    try:
        tier_name = request.form.get('tier_name', '').strip()
        min_amount = float(request.form.get('min_amount', 0))
        max_amount = request.form.get('max_amount', '').strip()
        bonus_percentage = float(request.form.get('bonus_percentage', 0))
        
        if not tier_name:
            flash('Tier name is required.', 'danger')
            return redirect(url_for('manage_bonus_tiers'))
        
        if min_amount < 0 or bonus_percentage < 0:
            flash('Amounts and percentage must be positive.', 'danger')
            return redirect(url_for('manage_bonus_tiers'))
        
        max_amount_value = float(max_amount) if max_amount else None
        
        db = get_db()
        cursor = db.cursor()
        org_id = session.get('organization_id')
        
        cursor.execute('''
            INSERT INTO prepaid_bonus_tiers 
            (organization_id, tier_name, min_amount, max_amount, bonus_percentage)
            VALUES (?, ?, ?, ?, ?)
        ''', (org_id, tier_name, min_amount, max_amount_value, bonus_percentage))
        
        db.commit()
        flash('Bonus tier created successfully!', 'success')
        
    except ValueError:
        flash('Invalid numeric values entered.', 'danger')
    except Exception as e:
        flash(f'Error creating bonus tier: {e}', 'danger')
    
    return redirect(url_for('manage_bonus_tiers'))

# ============================================================================
# INTEGRATION WITH EXISTING PAYMENT SYSTEM
# ============================================================================

def add_prepaid_payment_option():
    """Add prepaid payment option to existing payment forms"""
    # This function should be integrated into your existing payment routes
    # to allow members to pay using their prepaid balance
    pass

# ============================================================================
# UPDATE MEMBER PROFILE TO INCLUDE PREPAID BALANCE
# ============================================================================

def update_member_profile_with_prepaid():
    """Update member profile template to show prepaid balance"""
    # Add this to your member_profile route:
    """
    # Get prepaid balance
    balance_info = get_prepaid_balance(membership_id, session.get('organization_id'))
    
    # Pass to template
    return render_template('member_profile.html', 
                         member=member, 
                         prepaid_balance=balance_info,
                         ...)
    """
    pass

# ============================================================================
# ANALYTICS AND REPORTING
# ============================================================================

def get_prepaid_analytics(organization_id):
    """Get prepaid card analytics for dashboard"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        # Total prepaid metrics
        cursor.execute('''
            SELECT 
                COALESCE(SUM(current_balance), 0) as total_balance,
                COALESCE(SUM(total_recharged), 0) as total_recharged,
                COALESCE(SUM(total_spent), 0) as total_spent,
                COALESCE(SUM(total_bonus_earned), 0) as total_bonus,
                COUNT(*) as active_cards
            FROM prepaid_balances
            WHERE organization_id = ? AND current_balance > 0
        ''', (organization_id,))
        
        metrics = cursor.fetchone()
        
        # Recent transactions
        cursor.execute('''
            SELECT COUNT(*) 
            FROM prepaid_transactions
            WHERE organization_id = ? 
              AND transaction_date >= datetime('now', '-30 days')
        ''', (organization_id,))
        
        recent_transactions = cursor.fetchone()[0]
        
        return {
            'total_balance': metrics[0] if metrics else 0,
            'total_recharged': metrics[1] if metrics else 0,
            'total_spent': metrics[2] if metrics else 0,
            'total_bonus': metrics[3] if metrics else 0,
            'active_cards': metrics[4] if metrics else 0,
            'recent_transactions': recent_transactions
        }
        
    except Exception as e:
        print(f"Error getting prepaid analytics: {e}")
        return None


#=================================================================================================
# Whole checkin process
#================================================================================================

# ============================================================================
# CHECK-IN SYSTEM ROUTES AND FUNCTIONS
# ============================================================================

def is_member_checked_in(membership_id, organization_id):
    """Check if member is currently checked in"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        cursor.execute('''
            SELECT id, checkin_time, service_type
            FROM checkins
            WHERE membership_id = ? AND organization_id = ? AND status = 'checked_in'
            ORDER BY checkin_time DESC
            LIMIT 1
        ''', (membership_id, organization_id))
        
        result = cursor.fetchone()
        if result:
            return {
                'id': result[0],
                'checkin_time': result[1],
                'service_type': result[2],
                'is_checked_in': True
            }
        return {'is_checked_in': False}
        
    except Exception as e:
        print(f"Error checking member status: {e}")
        return {'is_checked_in': False}

def get_checkin_settings(organization_id):
    """Get check-in settings for organization"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        cursor.execute('''
            SELECT require_checkout, auto_checkout_hours, allow_multiple_checkins,
                   require_service_type, send_checkin_notifications
            FROM checkin_settings
            WHERE organization_id = ?
        ''', (organization_id,))
        
        result = cursor.fetchone()
        if result:
            return {
                'require_checkout': bool(result[0]),
                'auto_checkout_hours': result[1],
                'allow_multiple_checkins': bool(result[2]),
                'require_service_type': bool(result[3]),
                'send_checkin_notifications': bool(result[4])
            }
        else:
            # Create default settings
            cursor.execute('''
                INSERT INTO checkin_settings (organization_id)
                VALUES (?)
            ''', (organization_id,))
            db.commit()
            return {
                'require_checkout': False,
                'auto_checkout_hours': 24,
                'allow_multiple_checkins': False,
                'require_service_type': False,
                'send_checkin_notifications': True
            }
            
    except Exception as e:
        print(f"Error getting checkin settings: {e}")
        return {}

def get_service_types(org_id):
    """Get service types for an organization"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        cursor.execute('''
            SELECT id, name, description, color
            FROM service_types
            WHERE organization_id = ? AND is_active = 1
            ORDER BY name
        ''', (org_id,))
        
        return cursor.fetchall()
        
    except Exception as e:
        print(f"Error getting service types: {e}")
        return []

def get_all_service_types():
    """Get all available service types across all organizations for global admin"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        cursor.execute('''
            SELECT st.id, st.name, st.description, st.color, o.name as organization_name
            FROM service_types st
            JOIN organizations o ON st.organization_id = o.id
            WHERE st.is_active = 1
            ORDER BY o.name, st.name
        ''')
        
        return cursor.fetchall()
        
    except Exception as e:
        print(f"Error getting all service types: {e}")
        return []

def process_member_checkin(membership_id, organization_id, service_type=None, notes=""):
    """Process member check-in"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        # Get member details
        cursor.execute('''
            SELECT name, status, expiration_date FROM members
            WHERE membership_id = ? AND organization_id = ?
        ''', (membership_id, organization_id))
        
        member = cursor.fetchone()
        if not member:
            return False, "Member not found"
        
        name, status, expiration_date = member
        
        # Check member status
        if status != 'active':
            return False, f"Member status is {status}. Only active members can check in."
        
        # Check expiration
        if expiration_date:
            exp_date = datetime.strptime(expiration_date, '%Y-%m-%d').date()
            if exp_date < datetime.now().date():
                return False, "Membership has expired. Please renew to check in."
        
        # Get settings
        settings = get_checkin_settings(organization_id)
        
        # Check if already checked in
        current_status = is_member_checked_in(membership_id, organization_id)
        if current_status['is_checked_in'] and not settings.get('allow_multiple_checkins', False):
            return False, f"Member is already checked in since {current_status['checkin_time']}"
        
        # Process check-in
        admin_user_id = session.get('user_id')
        
        cursor.execute('''
            INSERT INTO checkins (membership_id, organization_id, service_type, notes, admin_user_id, status)
            VALUES (?, ?, ?, ?, ?, 'checked_in')
        ''', (membership_id, organization_id, service_type, notes, admin_user_id))
        
        checkin_id = cursor.lastrowid
        
        # Send notification if enabled
        if settings.get('send_checkin_notifications', True):
            send_checkin_notification(membership_id, organization_id, 'checkin', service_type)
        
        db.commit()
        
        return True, {
            'checkin_id': checkin_id,
            'member_name': name,
            'service_type': service_type,
            'checkin_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        }
        
    except Exception as e:
        print(f"Error processing checkin: {e}")
        return False, f"Check-in failed: {e}"

def process_member_checkout(membership_id, organization_id):
    """Process member check-out"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        # Find active check-in
        cursor.execute('''
            SELECT id, checkin_time, service_type
            FROM checkins
            WHERE membership_id = ? AND organization_id = ? AND status = 'checked_in'
            ORDER BY checkin_time DESC
            LIMIT 1
        ''', (membership_id, organization_id))
        
        checkin = cursor.fetchone()
        if not checkin:
            return False, "No active check-in found for this member"
        
        checkin_id, checkin_time, service_type = checkin
        
        # Update check-in record
        cursor.execute('''
            UPDATE checkins
            SET checkout_time = CURRENT_TIMESTAMP, status = 'checked_out'
            WHERE id = ?
        ''', (checkin_id,))
        
        # Send notification
        settings = get_checkin_settings(organization_id)
        if settings.get('send_checkin_notifications', True):
            send_checkin_notification(membership_id, organization_id, 'checkout', service_type)
        
        db.commit()
        
        return True, {
            'checkin_id': checkin_id,
            'checkout_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        }
        
    except Exception as e:
        print(f"Error processing checkout: {e}")
        return False, f"Check-out failed: {e}"

def send_checkin_notification(membership_id, organization_id, action, service_type=None):
    """Send check-in/out notification"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        # Get member details
        cursor.execute('''
            SELECT name, email, phone FROM members
            WHERE membership_id = ? AND organization_id = ?
        ''', (membership_id, organization_id))
        
        member = cursor.fetchone()
        if not member:
            return False
        
        name, email, phone = member
        
        if action == 'checkin':
            message = f"Hello {name}, you have successfully checked in"
            if service_type:
                message += f" for {service_type}"
            message += f" at {datetime.now().strftime('%H:%M')}. - MemberSync"
        else:
            message = f"Hello {name}, you have checked out at {datetime.now().strftime('%H:%M')}. Thank you for visiting! - MemberSync"
        
        # Send SMS if available
        if phone and validate_phone_number(phone):
            send_sms_notification(format_cameroon_phone(phone), message)
        
        # Log notification
        cursor.execute('''
            INSERT INTO notifications (membership_id, organization_id, type, message, sent_at)
            VALUES (?, ?, ?, ?, ?)
        ''', (membership_id, organization_id, f'checkin_{action}', message,
              datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
        
        db.commit()
        return True
        
    except Exception as e:
        print(f"Error sending checkin notification: {e}")
        return False

# ============================================================================
# CHECK-IN ROUTES
# ============================================================================

@app.route('/checkin')
@require_login
def checkin_dashboard():
    """Check-in dashboard with current status and quick actions"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        # Get organization_id with support for global admin switching
        org_id = session.get('organization_id')
        organizations = []
        
        # For global admins, get all organizations for switching
        if is_global_superadmin():
            cursor.execute('SELECT id, name FROM organizations WHERE status = "active" ORDER BY name')
            organizations = cursor.fetchall()
        
        # Get today's check-in statistics
        if is_global_superadmin():
            # Global admin: get stats from all organizations
            cursor.execute('''
                SELECT 
                    COUNT(*) as total_checkins,
                    COUNT(CASE WHEN status = 'checked_in' THEN 1 END) as currently_checked_in,
                    COUNT(DISTINCT membership_id) as unique_visitors
                FROM checkins
                WHERE date(checkin_time) = date('now')
            ''')
        else:
            # Org admin: get stats from specific organization
            cursor.execute('''
                SELECT 
                    COUNT(*) as total_checkins,
                    COUNT(CASE WHEN status = 'checked_in' THEN 1 END) as currently_checked_in,
                    COUNT(DISTINCT membership_id) as unique_visitors
                FROM checkins
                WHERE organization_id = ? AND date(checkin_time) = date('now')
            ''', (org_id,))
        
        today_stats = cursor.fetchone()
        
        # Get currently checked in members
        if is_global_superadmin():
            # Global admin: get from all organizations
            cursor.execute('''
                SELECT c.membership_id, m.name, c.checkin_time, c.service_type,
                       ROUND((julianday('now') - julianday(c.checkin_time)) * 24, 1) as hours_checked_in
                FROM checkins c
                JOIN members m ON c.membership_id = m.membership_id AND c.organization_id = m.organization_id
                WHERE c.status = 'checked_in'
                ORDER BY c.checkin_time DESC
            ''')
        else:
            # Org admin: get from specific organization
            cursor.execute('''
                SELECT c.membership_id, m.name, c.checkin_time, c.service_type,
                       ROUND((julianday('now') - julianday(c.checkin_time)) * 24, 1) as hours_checked_in
                FROM checkins c
                JOIN members m ON c.membership_id = m.membership_id AND c.organization_id = m.organization_id
                WHERE c.organization_id = ? AND c.status = 'checked_in'
                ORDER BY c.checkin_time DESC
            ''', (org_id,))
        
        current_checkins = cursor.fetchall()
        
        # Get recent check-ins (last 10)
        if is_global_superadmin():
            # Global admin: get from all organizations
            cursor.execute('''
                SELECT c.membership_id, m.name, c.checkin_time, c.checkout_time, 
                       c.service_type, c.status
                FROM checkins c
                JOIN members m ON c.membership_id = m.membership_id AND c.organization_id = m.organization_id
                ORDER BY c.checkin_time DESC
                LIMIT 10
            ''')
        else:
            # Org admin: get from specific organization
            cursor.execute('''
                SELECT c.membership_id, m.name, c.checkin_time, c.checkout_time, 
                       c.service_type, c.status
                FROM checkins c
                JOIN members m ON c.membership_id = m.membership_id AND c.organization_id = m.organization_id
                WHERE c.organization_id = ?
                ORDER BY c.checkin_time DESC
                LIMIT 10
            ''', (org_id,))
        
        recent_checkins = cursor.fetchall()
        
        # Get service types for quick actions
        if is_global_superadmin():
            # Global admin: get service types from all organizations
            service_types = get_all_service_types()
        else:
            # Org admin: get service types from specific organization
            service_types = get_service_types(org_id)
        
        return render_template('checkin_dashboard.html',
                             today_stats=today_stats,
                             current_checkins=current_checkins,
                             recent_checkins=recent_checkins,
                             service_types=service_types,
                             organizations=organizations)
        
    except Exception as e:
        flash(f'Error loading check-in dashboard: {e}', 'danger')
        return render_template('checkin_dashboard.html',
                             today_stats=(0, 0, 0),
                             current_checkins=[],
                             recent_checkins=[],
                             service_types=[],
                             organizations=[])

@app.route('/checkin/scan')
@require_login
def checkin_scan():
    """QR code scanner page for check-in"""
    org_id = session.get('organization_id')
    service_types = get_service_types(org_id)
    settings = get_checkin_settings(org_id)
    
    return render_template('checkin_scanner.html',
                         service_types=service_types,
                         settings=settings)

@app.route('/switch_organization/<int:org_id>', methods=['POST'])
@require_login
def switch_checkin_organization(org_id):
    """Switch organization for check-in dashboard (for global admins)"""
    try:
        if not is_global_superadmin():
            return {'success': False, 'error': 'Access denied'}
        
        # Verify organization exists
        db = get_db()
        cursor = db.cursor()
        cursor.execute('SELECT id, name FROM organizations WHERE id = ?', (org_id,))
        org = cursor.fetchone()
        
        if not org:
            return {'success': False, 'error': 'Organization not found'}
        
        # Update session with new organization
        session['organization_id'] = org_id
        session['organization_name'] = org[1]
        
        return {'success': True, 'message': f'Switched to {org[1]}'}
        
    except Exception as e:
        return {'success': False, 'error': str(e)}

@app.route('/checkin/process', methods=['POST'])
@require_login
def process_checkin():
    """Process check-in from QR scan or manual entry"""
    try:
        # Log request data for debugging
        print("\n=== Received check-in request ===")
        print(f"Request method: {request.method}")
        print(f"Content-Type: {request.content_type}")
        print(f"Form data: {request.form}")
        print(f"JSON data: {request.get_json(silent=True) or 'No JSON data'}")
        print(f"Request headers: {dict(request.headers)}")
        
        # Get data from form or JSON
        if request.is_json:
            data = request.get_json() or {}
            membership_id = str(data.get('membership_id', '')).strip()
            action = data.get('action', 'checkin')
            service_type = data.get('service_type', '')
            notes = data.get('notes', '')
        else:
            membership_id = request.form.get('membership_id', '').strip()
            action = request.form.get('action', 'checkin')
            service_type = request.form.get('service_type', '')
            notes = request.form.get('notes', '')
        
        print(f"Processing {action} for member: {membership_id}")
        
        if not membership_id:
            print("Error: No membership ID provided")
            return {'success': False, 'error': 'Membership ID is required'}
        
        # Get organization_id - use member data for global admins, session for org admins
        if is_global_superadmin():
            # Global admin: get organization_id from member data
            db = get_db()
            cursor = db.cursor()
            cursor.execute('SELECT organization_id FROM members WHERE membership_id = ?', (membership_id,))
            member_result = cursor.fetchone()
            if not member_result:
                return {'success': False, 'error': 'Member not found'}
            org_id = member_result[0]
        else:
            # Org admin: use session organization_id
            org_id = session.get('organization_id')
            if not org_id:
                return {'success': False, 'error': 'Organization not found'}
        
        print(f"Organization ID: {org_id}")
        print(f"Service type: {service_type}")
        print(f"Notes: {notes}")
        print("===============================\n")
        
        if action == 'checkin':
            success, result = process_member_checkin(membership_id, org_id, service_type, notes)
        elif action == 'checkout':
            success, result = process_member_checkout(membership_id, org_id)
        else:
            return {'success': False, 'error': 'Invalid action'}
        
        if success:
            return {'success': True, 'data': result}
        else:
            return {'success': False, 'error': result}
            
    except Exception as e:
        return {'success': False, 'error': f'Processing failed: {e}'}

@app.route('/checkin/member_info/<membership_id>')
@require_login
def checkin_member_info(membership_id):
    """Get member information for check-in verification"""
    try:
        db = get_db()
        cursor = db.cursor()
        org_id = session.get('organization_id')
        
        # Get member details
        cursor.execute('''
            SELECT m.membership_id, m.name, m.email, m.phone, m.membership_type,
                   m.expiration_date, m.status, m.photo_filename
            FROM members m
            WHERE m.membership_id = ? AND m.organization_id = ?
        ''', (membership_id, org_id))
        
        member = cursor.fetchone()
        if not member:
            return {'success': False, 'error': 'Member not found'}
        
        # Get prepaid balance
        balance_info = get_prepaid_balance(membership_id, org_id)
        
        # Check current check-in status
        checkin_status = is_member_checked_in(membership_id, org_id)
        
        # Calculate expiry information
        expiry_status = 'unknown'
        days_until_expiry = None
        
        if member[5]:  # expiration_date
            try:
                exp_date = datetime.strptime(member[5], '%Y-%m-%d').date()
                today = datetime.now().date()
                days_until_expiry = (exp_date - today).days
                
                if days_until_expiry < 0:
                    expiry_status = 'expired'
                elif days_until_expiry <= 7:
                    expiry_status = 'warning'
                else:
                    expiry_status = 'active'
            except ValueError:
                expiry_status = 'invalid'
        
        member_data = {
            'membership_id': member[0],
            'name': member[1],
            'email': member[2],
            'phone': member[3],
            'membership_type': member[4],
            'expiration_date': member[5],
            'status': member[6],
            'photo_filename': member[7],
            'expiry_status': expiry_status,
            'days_until_expiry': days_until_expiry,
            'prepaid_balance': balance_info['current_balance'] if balance_info else 0,
            'checkin_status': checkin_status
        }
        
        return {'success': True, 'member': member_data}
        
    except Exception as e:
        return {'success': False, 'error': f'Error getting member info: {e}'}

@app.route('/checkin/status')
@require_login
def checkin_status():
    """Get current check-in status for navbar updates"""
    try:
        db = get_db()
        cursor = db.cursor()
        org_id = session.get('organization_id')
        
        cursor.execute('''
            SELECT COUNT(*) FROM checkins
            WHERE organization_id = ? AND status = 'checked_in'
        ''', (org_id,))
        
        active_count = cursor.fetchone()[0]
        
        return {'success': True, 'active_count': active_count}
        
    except Exception as e:
        return {'success': False, 'error': str(e)}

@app.route('/checkin/history/<membership_id>')
@require_login
@require_member_access
def member_checkin_history(membership_id):
    """View check-in history for a specific member"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        # Get organization_id - use member data for global admins, session for org admins
        if is_global_superadmin():
            # Global admin: get organization_id from member data
            cursor.execute('SELECT organization_id FROM members WHERE membership_id = ?', (membership_id,))
            member_result = cursor.fetchone()
            if not member_result:
                flash('Member not found.', 'danger')
                return redirect(url_for('members'))
            org_id = member_result[0]
        else:
            # Org admin: use session organization_id
            org_id = session.get('organization_id')
            if not org_id:
                flash('Organization not found.', 'danger')
                return redirect(url_for('members'))
        
        # Get member details
        cursor.execute('''
            SELECT name, membership_type, status FROM members
            WHERE membership_id = ? AND organization_id = ?
        ''', (membership_id, org_id))
        
        member = cursor.fetchone()
        if not member:
            flash('Member not found.', 'danger')
            return redirect(url_for('members'))
        
        # Get check-in history
        cursor.execute('''
            SELECT checkin_time, checkout_time, service_type, status, notes,
                   CASE 
                       WHEN checkout_time IS NOT NULL THEN 
                           ROUND((julianday(checkout_time) - julianday(checkin_time)) * 24, 1)
                       ELSE 
                           ROUND((julianday('now') - julianday(checkin_time)) * 24, 1)
                   END as duration_hours
            FROM checkins
            WHERE membership_id = ? AND organization_id = ?
            ORDER BY checkin_time DESC
        ''', (membership_id, org_id))
        
        checkin_history = cursor.fetchall()
        
        # Get statistics
        cursor.execute('''
            SELECT 
                COUNT(*) as total_visits,
                COUNT(CASE 
                    WHEN date(checkin_time) >= date('now', '-30 days') 
                    THEN 1 
                END) as visits_last_30_days,
                AVG(CASE 
                    WHEN checkout_time IS NOT NULL THEN 
                        (julianday(checkout_time) - julianday(checkin_time)) * 24
                    ELSE NULL 
                END) as avg_duration_hours
            FROM checkins
            WHERE membership_id = ? AND organization_id = ?
        ''', (membership_id, org_id))
        
        stats = cursor.fetchone()
        
        return render_template('member_checkin_history.html',
                             member=member,
                             membership_id=membership_id,
                             checkin_history=checkin_history,
                             stats=stats)
        
    except Exception as e:
        flash(f'Error loading check-in history: {e}', 'danger')
        return redirect(url_for('members'))

@app.route('/checkin/reports')
@require_login
def checkin_reports():
    """Check-in reports and analytics"""
    try:
        db = get_db()
        cursor = db.cursor()
        org_id = session.get('organization_id')
        
        # Date range from request (default last 30 days)
        start_date = request.args.get('start_date', (datetime.now() - timedelta(days=30)).strftime('%Y-%m-%d'))
        end_date = request.args.get('end_date', datetime.now().strftime('%Y-%m-%d'))
        
        # Daily statistics (for daily chart)
        cursor.execute('''
            SELECT 
                date(checkin_time) as check_date,
                COUNT(*) as total_checkins,
                COUNT(DISTINCT membership_id) as unique_visitors,
                AVG(CASE 
                    WHEN checkout_time IS NOT NULL THEN 
                        (julianday(checkout_time) - julianday(checkin_time)) * 24
                    ELSE NULL 
                END) as avg_duration
            FROM checkins
            WHERE organization_id = ? 
              AND date(checkin_time) BETWEEN ? AND ?
            GROUP BY date(checkin_time)
            ORDER BY check_date DESC
        ''', (org_id, start_date, end_date))
        
        daily_breakdown = cursor.fetchall()
        
        # Service type statistics (for service chart)
        cursor.execute('''
            SELECT 
                COALESCE(service_type, 'No Service') as service,
                COUNT(*) as count
            FROM checkins
            WHERE organization_id = ? 
              AND date(checkin_time) BETWEEN ? AND ?
            GROUP BY service_type
            ORDER BY count DESC
        ''', (org_id, start_date, end_date))
        
        service_breakdown = cursor.fetchall()
        
        # Hourly distribution (for hourly chart)
        cursor.execute('''
            SELECT 
                strftime('%H', checkin_time) as hour,
                COUNT(*) as count
            FROM checkins
            WHERE organization_id = ? 
              AND date(checkin_time) BETWEEN ? AND ?
            GROUP BY strftime('%H', checkin_time)
            ORDER BY hour
        ''', (org_id, start_date, end_date))
        
        hourly_breakdown = cursor.fetchall()
        
        # Top visitors
        cursor.execute('''
            SELECT 
                c.membership_id,
                m.name,
                COUNT(*) as visit_count,
                MAX(c.checkin_time) as last_visit
            FROM checkins c
            JOIN members m ON c.membership_id = m.membership_id AND c.organization_id = m.organization_id
            WHERE c.organization_id = ? 
              AND date(c.checkin_time) BETWEEN ? AND ?
            GROUP BY c.membership_id, m.name
            ORDER BY visit_count DESC
            LIMIT 10
        ''', (org_id, start_date, end_date))
        
        top_visitors = cursor.fetchall()
        
        # Calculate summary statistics
        cursor.execute('''
            SELECT 
                COUNT(*) as total_checkins,
                COUNT(DISTINCT membership_id) as unique_members,
                AVG(CASE 
                    WHEN checkout_time IS NOT NULL THEN 
                        (julianday(checkout_time) - julianday(checkin_time)) * 24
                    ELSE NULL 
                END) as avg_duration
            FROM checkins
            WHERE organization_id = ? 
              AND date(checkin_time) BETWEEN ? AND ?
        ''', (org_id, start_date, end_date))
        
        summary = cursor.fetchone()
        
        return render_template('checkin_reports.html',
                             summary=summary,
                             daily_breakdown=daily_breakdown,
                             service_breakdown=service_breakdown,
                             hourly_breakdown=hourly_breakdown,
                             top_visitors=top_visitors,
                             start_date=start_date,
                             end_date=end_date)
        
    except Exception as e:
        flash(f'Error loading reports: {e}', 'danger')
        return render_template('checkin_reports.html',
                             summary=None,
                             daily_breakdown=[],
                             service_breakdown=[],
                             hourly_breakdown=[],
                             top_visitors=[],
                             start_date=start_date,
                             end_date=end_date)

@app.route('/checkin/settings', methods=['GET', 'POST'])
@require_login
@require_superadmin
def checkin_settings():
    """Manage check-in settings"""
    org_id = session.get('organization_id')
    
    if request.method == 'POST':
        try:
            require_checkout = bool(request.form.get('require_checkout'))
            auto_checkout_hours = int(request.form.get('auto_checkout_hours', 24))
            allow_multiple_checkins = bool(request.form.get('allow_multiple_checkins'))
            require_service_type = bool(request.form.get('require_service_type'))
            send_checkin_notifications = bool(request.form.get('send_checkin_notifications'))
            
            db = get_db()
            cursor = db.cursor()
            
            cursor.execute('''
                UPDATE checkin_settings
                SET require_checkout = ?, auto_checkout_hours = ?, 
                    allow_multiple_checkins = ?, require_service_type = ?,
                    send_checkin_notifications = ?, updated_at = CURRENT_TIMESTAMP
                WHERE organization_id = ?
            ''', (require_checkout, auto_checkout_hours, allow_multiple_checkins,
                  require_service_type, send_checkin_notifications, org_id))
            
            if cursor.rowcount == 0:
                # Insert if not exists
                cursor.execute('''
                    INSERT INTO checkin_settings 
                    (organization_id, require_checkout, auto_checkout_hours, 
                     allow_multiple_checkins, require_service_type, send_checkin_notifications)
                    VALUES (?, ?, ?, ?, ?, ?)
                ''', (org_id, require_checkout, auto_checkout_hours, allow_multiple_checkins,
                      require_service_type, send_checkin_notifications))
            
            db.commit()
            flash('Check-in settings updated successfully!', 'success')
            
        except Exception as e:
            flash(f'Error updating settings: {e}', 'danger')
    
    # Get current settings
    settings = get_checkin_settings(org_id)
    service_types = get_service_types(org_id)
    
    return render_template('checkin_settings.html',
                         settings=settings,
                         service_types=service_types)


# Add these routes to your app.py file after the existing check-in routes

@app.route('/checkin/member_status/<membership_id>')
@require_login
def checkin_member_status(membership_id):
    """Get member status for check-in verification - AJAX endpoint"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        # Get organization_id - use member data for global admins, session for org admins
        if is_global_superadmin():
            # Global admin: get organization_id from member data
            # Normalize membership ID format (handle both MBR/0001 and MBR-0001)
            normalized_id = membership_id.replace('/', '-')
            cursor.execute('SELECT organization_id FROM members WHERE membership_id = ? OR membership_id = ?', (membership_id, normalized_id))
            member_result = cursor.fetchone()
            if not member_result:
                return {
                    'success': False, 
                    'error': f'Member {membership_id} not found'
                }
            org_id = member_result[0]
        else:
            # Org admin: use session organization_id
            org_id = session.get('organization_id')
            if not org_id:
                return {
                    'success': False, 
                    'error': 'Organization not found'
                }
        
        # Normalize membership ID format (handle both MBR/0001 and MBR-0001)
        normalized_id = membership_id.replace('/', '-')
        
        # Get member details with all required information
        cursor.execute('''
            SELECT m.membership_id, m.name, m.email, m.phone, m.membership_type,
                   m.expiration_date, m.status, m.payment_status, m.photo_filename,
                   m.created_at, o.name as org_name
            FROM members m
            JOIN organizations o ON m.organization_id = o.id
            WHERE (m.membership_id = ? OR m.membership_id = ?) AND m.organization_id = ?
        ''', (membership_id, normalized_id, org_id))
        
        member_row = cursor.fetchone()
        if not member_row:
            return {
                'success': False, 
                'error': f'Member {membership_id} not found in your organization'
            }
        
        # Convert to dict for easier handling
        member = {
            'membership_id': member_row[0],
            'name': member_row[1],
            'email': member_row[2] or '',
            'phone': member_row[3] or '',
            'membership_type': member_row[4] or '',
            'expiration_date': member_row[5],
            'status': member_row[6],
            'payment_status': member_row[7] or 'Unknown',
            'photo_filename': member_row[8],
            'created_at': member_row[9],
            'org_name': member_row[10]
        }
        
        # Validation checks
        validation_errors = []
        
        # Check member status
        if member['status'] != 'active':
            validation_errors.append(f"Member status is '{member['status']}'. Only active members can check in.")
        
        # Check expiration
        days_until_expiry = None
        expiry_status = 'unknown'
        expiration_display = 'Not specified'
        
        if member['expiration_date']:
            try:
                exp_date = datetime.strptime(member['expiration_date'], '%Y-%m-%d').date()
                today = datetime.now().date()
                days_until_expiry = (exp_date - today).days
                
                if days_until_expiry < 0:
                    expiry_status = 'expired'
                    expiration_display = f"Expired {abs(days_until_expiry)} days ago"
                    validation_errors.append("Membership has expired. Please renew to check in.")
                elif days_until_expiry == 0:
                    expiry_status = 'expires_today'
                    expiration_display = "Expires today"
                elif days_until_expiry <= 7:
                    expiry_status = 'warning'
                    expiration_display = f"Expires in {days_until_expiry} days"
                else:
                    expiry_status = 'active'
                    expiration_display = f"Valid for {days_until_expiry} days"
                    
            except ValueError:
                expiry_status = 'invalid'
                expiration_display = 'Invalid date format'
                validation_errors.append("Invalid expiration date format.")
        
        # Get current check-in status
        checkin_status = is_member_checked_in(member['membership_id'], org_id)
        
        # Get prepaid balance
        prepaid_balance = get_prepaid_balance(member['membership_id'], org_id)
        if not prepaid_balance:
            prepaid_balance = {
                'current_balance': 0.0,
                'total_recharged': 0.0,
                'total_spent': 0.0,
                'total_bonus_earned': 0.0
            }
        
        # Format prepaid balance for display
        currency_symbol = get_currency_symbol()
        prepaid_display = {
            'current_balance': prepaid_balance['current_balance'],
            'formatted_balance': f"{currency_symbol}{prepaid_balance['current_balance']:.2f}",
            'total_recharged': prepaid_balance['total_recharged'],
            'total_spent': prepaid_balance['total_spent'],
            'total_bonus_earned': prepaid_balance['total_bonus_earned']
        }
        
        # Prepare member data for response
        member_data = {
            'membership_id': member['membership_id'],
            'name': member['name'],
            'email': member['email'],
            'phone': member['phone'],
            'membership_type': member['membership_type'],
            'expiration_date': member['expiration_date'],
            'status': member['status'],
            'payment_status': member['payment_status'],
            'photo_filename': member['photo_filename'],
            'photo_url': url_for('member_photo', membership_id=member['membership_id']) if member['photo_filename'] else url_for('static', filename='images/default-avatar.png'),
            'days_until_expiry': days_until_expiry,
            'expiry_status': expiry_status,
            'expiration_display': expiration_display
        }
        
        # Return response
        if validation_errors:
            return {
                'success': False,
                'error': '; '.join(validation_errors),
                'member': member_data,
                'checkin_status': checkin_status,
                'prepaid_balance': prepaid_display
            }
        else:
            return {
                'success': True,
                'member': member_data,
                'checkin_status': checkin_status,
                'prepaid_balance': prepaid_display
            }
            
    except Exception as e:
        print(f"Error in checkin_member_status: {e}")
        return {
            'success': False, 
            'error': f'Error checking member status: {str(e)}'
        }

@app.route('/checkin/process', methods=['POST'])
@require_login
def checkin_process():
    """Process check-in from scanner - AJAX endpoint"""
    try:
        data = request.get_json()
        if not data:
            return {'success': False, 'error': 'No data received'}
        
        membership_id = data.get('membership_id', '').strip()
        service_type = data.get('service_type', '').strip()
        location_id = data.get('location_id')
        notes = data.get('notes', '').strip()
        
        if not membership_id:
            return {'success': False, 'error': 'Membership ID is required'}
        
        # Normalize membership ID format
        membership_id = membership_id.replace('/', '-')
        
        # Get organization_id - use member data for global admins, session for org admins
        if is_global_superadmin():
            # Global admin: get organization_id from member data
            db = get_db()
            cursor = db.cursor()
            cursor.execute('SELECT organization_id FROM members WHERE membership_id = ?', (membership_id,))
            member_result = cursor.fetchone()
            if not member_result:
                return {'success': False, 'error': 'Member not found'}
            org_id = member_result[0]
        else:
            # Org admin: use session organization_id
            org_id = session.get('organization_id')
            if not org_id:
                return {'success': False, 'error': 'Organization not found'}
        
        admin_user_id = session.get('user_id')
        
        # Process the check-in
        success, result = process_member_checkin(
            membership_id, org_id, service_type, notes, location_id, admin_user_id
        )
        
        if success:
            return {
                'success': True,
                'data': {
                    'message': f"✅ {result['member_name']} checked in successfully!",
                    'member_name': result['member_name'],
                    'service_type': result.get('service_type'),
                    'checkin_time': result.get('checkin_time'),
                    'checkin_id': result.get('checkin_id')
                }
            }
        else:
            return {'success': False, 'error': result}
            
    except Exception as e:
        print(f"Error in checkin_process: {e}")
        return {'success': False, 'error': f'Processing error: {str(e)}'}

@app.route('/checkin/checkout', methods=['POST'])
@require_login
def checkin_checkout():
    """Process check-out from scanner - AJAX endpoint"""
    try:
        data = request.get_json()
        if not data:
            return {'success': False, 'error': 'No data received'}
        
        membership_id = data.get('membership_id', '').strip()
        notes = data.get('notes', '').strip()
        
        if not membership_id:
            return {'success': False, 'error': 'Membership ID is required'}
        
        # Normalize membership ID format
        membership_id = membership_id.replace('/', '-')
        
        # Get organization_id - use member data for global admins, session for org admins
        if is_global_superadmin():
            # Global admin: get organization_id from member data
            db = get_db()
            cursor = db.cursor()
            cursor.execute('SELECT organization_id FROM members WHERE membership_id = ?', (membership_id,))
            member_result = cursor.fetchone()
            if not member_result:
                return {'success': False, 'error': 'Member not found'}
            org_id = member_result[0]
        else:
            # Org admin: use session organization_id
            org_id = session.get('organization_id')
            if not org_id:
                return {'success': False, 'error': 'Organization not found'}
        
        # Process the check-out
        success, result = process_member_checkout(membership_id, org_id, notes)
        
        if success:
            return {
                'success': True,
                'data': {
                    'message': f"👋 {result.get('member_name', 'Member')} checked out successfully!",
                    'member_name': result.get('member_name'),
                    'checkout_time': result.get('checkout_time'),
                    'duration': result.get('duration')
                }
            }
        else:
            return {'success': False, 'error': result}
            
    except Exception as e:
        print(f"Error in checkin_checkout: {e}")
        return {'success': False, 'error': f'Checkout error: {str(e)}'}

@app.route('/checkin/quick_checkout/<membership_id>', methods=['POST'])
@require_login
@require_member_access
def quick_checkout(membership_id):
    """Quick checkout for member history page"""
    try:
        # Get organization_id - use member data for global admins, session for org admins
        if is_global_superadmin():
            # Global admin: get organization_id from member data
            db = get_db()
            cursor = db.cursor()
            cursor.execute('SELECT organization_id FROM members WHERE membership_id = ?', (membership_id,))
            member_result = cursor.fetchone()
            if not member_result:
                flash('Member not found.', 'danger')
                return redirect(url_for('member_checkin_history', membership_id=membership_id))
            org_id = member_result[0]
        else:
            # Org admin: use session organization_id
            org_id = session.get('organization_id')
            if not org_id:
                flash('Organization not found.', 'danger')
                return redirect(url_for('member_checkin_history', membership_id=membership_id))
        
        success, result = process_member_checkout(membership_id, org_id)
        
        if success:
            flash(f"✅ Member checked out successfully!", 'success')
        else:
            flash(f"❌ Checkout failed: {result}", 'danger')
            
    except Exception as e:
        flash(f"Error processing checkout: {e}", 'danger')
    
    return redirect(url_for('member_checkin_history', membership_id=membership_id))

# Updated helper functions with better error handling and member name support

def process_member_checkin(membership_id, organization_id, service_type=None, notes="", location_id=None, admin_user_id=None):
    """Enhanced process member check-in with better error handling"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        # Get member details
        cursor.execute('''
            SELECT name, status, expiration_date FROM members
            WHERE membership_id = ? AND organization_id = ?
        ''', (membership_id, organization_id))
        
        member = cursor.fetchone()
        if not member:
            return False, "Member not found"
        
        name, status, expiration_date = member
        
        # Check member status
        if status != 'active':
            return False, f"Member status is {status}. Only active members can check in."
        
        # Check expiration
        if expiration_date:
            try:
                exp_date = datetime.strptime(expiration_date, '%Y-%m-%d').date()
                if exp_date < datetime.now().date():
                    return False, "Membership has expired. Please renew to check in."
            except ValueError:
                return False, "Invalid expiration date format."
        
        # Get settings
        settings = get_checkin_settings(organization_id)
        
        # Check if already checked in
        current_status = is_member_checked_in(membership_id, organization_id)
        if current_status['is_checked_in'] and not settings.get('allow_multiple_checkins', False):
            return False, f"Member is already checked in since {current_status['checkin_time']}"
        
        # Get current user ID if not provided
        if not admin_user_id:
            admin_user_id = session.get('user_id')
        
        # Process check-in
        cursor.execute('''
            INSERT INTO checkins (membership_id, organization_id, service_type, notes, admin_user_id, status, location_id)
            VALUES (?, ?, ?, ?, ?, 'checked_in', ?)
        ''', (membership_id, organization_id, service_type, notes, admin_user_id, location_id))
        
        checkin_id = cursor.lastrowid
        
        # Send notification if enabled
        if settings.get('send_checkin_notifications', True):
            send_checkin_notification(membership_id, organization_id, 'checkin', service_type)
        
        db.commit()
        
        return True, {
            'checkin_id': checkin_id,
            'member_name': name,
            'service_type': service_type,
            'checkin_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        }
        
    except Exception as e:
        print(f"Error processing checkin: {e}")
        return False, f"Check-in failed: {e}"

def process_member_checkout(membership_id, organization_id, notes=""):
    """Enhanced process member check-out with better error handling"""
    try:
        db = get_db()
        cursor = db.cursor()
        
        # Get member name
        cursor.execute('''
            SELECT name FROM members
            WHERE membership_id = ? AND organization_id = ?
        ''', (membership_id, organization_id))
        
        member_result = cursor.fetchone()
        member_name = member_result[0] if member_result else "Unknown Member"
        
        # Find active check-in
        cursor.execute('''
            SELECT id, checkin_time, service_type
            FROM checkins
            WHERE membership_id = ? AND organization_id = ? AND status = 'checked_in'
            ORDER BY checkin_time DESC
            LIMIT 1
        ''', (membership_id, organization_id))
        
        checkin = cursor.fetchone()
        if not checkin:
            return False, "No active check-in found for this member"
        
        checkin_id, checkin_time, service_type = checkin
        
        # Calculate duration
        try:
            checkin_dt = datetime.strptime(checkin_time, '%Y-%m-%d %H:%M:%S')
            duration_hours = (datetime.now() - checkin_dt).total_seconds() / 3600
            duration_text = f"{duration_hours:.1f} hours"
        except:
            duration_text = "Unknown"
        
        # Update check-in record
        cursor.execute('''
            UPDATE checkins
            SET checkout_time = CURRENT_TIMESTAMP, status = 'checked_out', notes = COALESCE(notes || '; ' || ?, notes, ?)
            WHERE id = ?
        ''', (notes, notes, checkin_id))
        
        # Send notification
        settings = get_checkin_settings(organization_id)
        if settings.get('send_checkin_notifications', True):
            send_checkin_notification(membership_id, organization_id, 'checkout', service_type)
        
        db.commit()
        
        return True, {
            'checkin_id': checkin_id,
            'member_name': member_name,
            'checkout_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            'duration': duration_text
        }
        
    except Exception as e:
        print(f"Error processing checkout: {e}")
        return False, f"Check-out failed: {e}"

def can_access_organization_member(membership_id, organization_id):
    """Check if current user can access a specific member"""
    try:
        if is_global_superadmin():
            return True
        
        if is_org_superadmin():
            return get_user_organization_id() == organization_id
        
        # Regular users can only access members in their organization
        return get_user_organization_id() == organization_id
        
    except Exception:
        return False

# Add a function to get default dashboard data in case of errors
def default_dashboard_data():
    """Return default empty data for dashboard in case of errors"""
    return {
        'stats': {'total_members': 0, 'active_members': 0, 'expired_members': 0, 'paid_members': 0, 'unpaid_members': 0},
        'recent_payments': [],
        'recent_prepaid_transactions': [],
        'prepaid_analytics': {'total_balance': 0, 'total_recharged': 0, 'total_spent': 0, 'total_bonus': 0, 'active_cards': 0, 'recent_transactions': 0},
        'checkin_stats': {'todays_checkins': 0, 'currently_checked_in': 0, 'unique_visitors_today': 0},
        'expiring_memberships': [],
        'accessible_orgs': [],
        'selected_org_id': None,
        'is_global_superadmin': False,
        'is_org_superadmin': False,
        'total_members': 0,
        'active_members': 0,
        'expired_members': 0,
        'paid_members': 0,
        'unpaid_members': 0,
        'total_payments': 0,
        'expiring_soon': 0,
        'recent_members': [],
        'member_chart_labels': [],
        'member_chart_values': [],
        'payment_chart_labels': [],
        'payment_chart_values': []
    }

#=================================================================================================

if __name__ == "__main__":
    with app.app_context():
        if not init_db_safely():
            print("❌ Database initialization failed. Please check the errors above.")
            print("\n🔧 TROUBLESHOOTING:")
            print("1. Delete the 'database.db' file if it exists")
            print("2. Restart the application")
            print("3. Check file permissions in the directory")
            
            # Ask user if they want to delete the database file
            if os.path.exists(DATABASE):
                response = input(f"\n⚠️  Delete corrupted database file '{DATABASE}'? (y/N): ")
                if response.lower() in ['y', 'yes']:
                    try:
                        os.remove(DATABASE)
                        print(f"✅ Deleted {DATABASE}")
                        print("🔄 Please restart the application now.")
                    except Exception as e:
                        print(f"❌ Failed to delete database: {e}")
            exit(1)

    print("\n" + "="*60)
    print("🚀 MemberSync Flask Application Starting...")
    print("="*60)
    print("📱 Access your application at: http://localhost:5000")
    print("🔐 Default global admin login:")
    print("   Username: globaladmin")
    print("   Password: ChangeMe123!")
    print("="*60)
    
    app.run(debug=True, host='0.0.0.0', port=5000)
