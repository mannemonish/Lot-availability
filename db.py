"""
Extended Database for Lot Availability
Add this to your existing db.py or use as replacement
"""

import os
import sqlite3
import hashlib
import secrets
from pathlib import Path
from datetime import datetime

BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

DB_PATH = DATA_DIR / "sightline.db"


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_conn()
    cur = conn.cursor()

    # Users table (existing)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        email TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    # Vehicles table (existing)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS vehicles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        license_plate TEXT NOT NULL,
        car_type TEXT,
        car_color TEXT,
        car_make TEXT,
        permit_type TEXT NOT NULL,
        FOREIGN KEY(user_id) REFERENCES users(id)
    )
    """)

    # ========== NEW: Parking Lots ==========
    cur.execute("""
    CREATE TABLE IF NOT EXISTS lots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        lot_type TEXT NOT NULL,
        total_spots INTEGER DEFAULT 0,
        latitude REAL,
        longitude REAL,
        address TEXT,
        hourly_rate REAL DEFAULT 0,
        is_paid INTEGER DEFAULT 0,
        is_active INTEGER DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    # ========== NEW: Parking Spots ==========
    cur.execute("""
    CREATE TABLE IF NOT EXISTS spots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lot_id INTEGER NOT NULL,
        spot_number TEXT NOT NULL,
        spot_type TEXT DEFAULT 'regular',
        is_reserved INTEGER DEFAULT 0,
        reserved_user_id INTEGER,
        cx INTEGER,
        cy INTEGER,
        width INTEGER,
        height INTEGER,
        FOREIGN KEY(lot_id) REFERENCES lots(id),
        FOREIGN KEY(reserved_user_id) REFERENCES users(id)
    )
    """)

    # ========== NEW: Spot Status (real-time) ==========
    cur.execute("""
    CREATE TABLE IF NOT EXISTS spot_status (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        spot_id INTEGER NOT NULL,
        status TEXT DEFAULT 'unknown',
        last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        detected_plate TEXT,
        FOREIGN KEY(spot_id) REFERENCES spots(id)
    )
    """)

    # ========== NEW: Parking Sessions (paid parking) ==========
    cur.execute("""
    CREATE TABLE IF NOT EXISTS parking_sessions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        lot_id INTEGER NOT NULL,
        spot_id INTEGER,
        license_plate TEXT,
        entry_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        exit_time TIMESTAMP,
        duration_minutes INTEGER,
        amount_due REAL DEFAULT 0,
        paid INTEGER DEFAULT 0,
        payment_method TEXT,
        FOREIGN KEY(user_id) REFERENCES users(id),
        FOREIGN KEY(lot_id) REFERENCES lots(id),
        FOREIGN KEY(spot_id) REFERENCES spots(id)
    )
    """)

    # ========== NEW: Availability History (analytics) ==========
    cur.execute("""
    CREATE TABLE IF NOT EXISTS availability_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lot_id INTEGER NOT NULL,
        timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        total_spots INTEGER,
        open_spots INTEGER,
        taken_spots INTEGER,
        FOREIGN KEY(lot_id) REFERENCES lots(id)
    )
    """)

    # ========== NEW: Reservations ==========
    cur.execute("""
    CREATE TABLE IF NOT EXISTS reservations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        lot_id INTEGER NOT NULL,
        spot_id INTEGER,
        spot_number TEXT,
        photo_url TEXT,
        is_active INTEGER DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(user_id) REFERENCES users(id),
        FOREIGN KEY(lot_id) REFERENCES lots(id),
        FOREIGN KEY(spot_id) REFERENCES spots(id)
    )
    """)

    # ========== NEW: AI-Generated Lot Maps ==========
    cur.execute("""
    CREATE TABLE IF NOT EXISTS lot_maps (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        lot_id INTEGER NOT NULL UNIQUE,
        map_data TEXT NOT NULL,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(lot_id) REFERENCES lots(id)
    )
    """)

    # Insert default lots if none exist
    cur.execute("SELECT COUNT(*) FROM lots")
    if cur.fetchone()[0] == 0:
        default_lots = [
            ("Commuter Lot A", "commuter", 50, 0, 33.7756, -84.3963, "100 Commuter Dr"),
            ("Commuter Lot B", "commuter", 75, 0, 33.7761, -84.3955, "200 Commuter Dr"),
            ("Resident Lot", "resident", 100, 0, 33.7770, -84.3948, "50 Resident Way"),
            ("Faculty Lot", "faculty", 30, 0, 33.7745, -84.3970, "10 Faculty Rd"),
            ("Visitor Parking", "visitor", 20, 1, 33.7750, -84.3980, "5 Visitor Ln"),
            ("Parking Deck", "paid", 200, 1, 33.7758, -84.3942, "300 Deck Blvd"),
        ]
        cur.executemany(
            "INSERT INTO lots (name, lot_type, total_spots, is_paid, latitude, longitude, address) VALUES (?, ?, ?, ?, ?, ?, ?)",
            default_lots
        )

    conn.commit()
    conn.close()


# ============ PASSWORD HELPERS ============

def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    hashed = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), salt.encode(), 100000
    ).hex()
    return f"{salt}${hashed}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt, old_hash = stored.split("$", 1)
        new_hash = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), salt.encode(), 100000
        ).hex()
        return secrets.compare_digest(new_hash, old_hash)
    except Exception:
        return False


def normalize_plate(text: str) -> str:
    return "".join(ch for ch in text.upper() if ch.isalnum())


# ============ USER FUNCTIONS ============

def create_user(name: str, email: str, password: str):
    conn = get_conn()
    cur = conn.cursor()
    pw_hash = hash_password(password)

    try:
        cur.execute(
            "INSERT INTO users (name, email, password_hash) VALUES (?, ?, ?)",
            (name.strip(), email.strip().lower(), pw_hash)
        )
        conn.commit()
        user_id = cur.lastrowid
        conn.close()
        return {"ok": True, "user_id": user_id}
    except sqlite3.IntegrityError:
        conn.close()
        return {"ok": False, "message": "Email already exists."}


def authenticate_user(email: str, password: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE email = ?", (email.strip().lower(),))
    user = cur.fetchone()
    conn.close()

    if not user:
        return None

    if verify_password(password, user["password_hash"]):
        return dict(user)
    return None


def get_user(user_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, name, email FROM users WHERE id = ?", (user_id,))
    user = cur.fetchone()
    conn.close()
    return dict(user) if user else None


# ============ VEHICLE FUNCTIONS ============

def upsert_vehicle(user_id: int, license_plate: str, car_type: str, car_color: str, car_make: str, permit_type: str):
    conn = get_conn()
    cur = conn.cursor()

    cur.execute("SELECT id FROM vehicles WHERE user_id = ?", (user_id,))
    existing = cur.fetchone()

    normalized_plate = normalize_plate(license_plate)

    if existing:
        cur.execute("""
            UPDATE vehicles
            SET license_plate = ?, car_type = ?, car_color = ?, car_make = ?, permit_type = ?
            WHERE user_id = ?
        """, (normalized_plate, car_type, car_color, car_make, permit_type, user_id))
    else:
        cur.execute("""
            INSERT INTO vehicles (user_id, license_plate, car_type, car_color, car_make, permit_type)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (user_id, normalized_plate, car_type, car_color, car_make, permit_type))

    conn.commit()
    conn.close()
    return {"ok": True}


def get_vehicle(user_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM vehicles WHERE user_id = ?", (user_id,))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


# ============ LOT FUNCTIONS ============

def get_all_lots():
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM lots WHERE is_active = 1 ORDER BY name")
    rows = cur.fetchall()
    conn.close()
    return [dict(row) for row in rows]


def get_lot(lot_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM lots WHERE id = ?", (lot_id,))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def get_lots_by_type(lot_type: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM lots WHERE lot_type = ? AND is_active = 1", (lot_type,))
    rows = cur.fetchall()
    conn.close()
    return [dict(row) for row in rows]


def create_lot(name: str, lot_type: str, total_spots: int, is_paid: bool = False, hourly_rate: float = 0):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO lots (name, lot_type, total_spots, is_paid, hourly_rate) VALUES (?, ?, ?, ?, ?)",
        (name, lot_type, total_spots, 1 if is_paid else 0, hourly_rate)
    )
    conn.commit()
    lot_id = cur.lastrowid
    conn.close()
    return {"ok": True, "lot_id": lot_id}


def update_lot_capacity(lot_id: int, total_spots: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("UPDATE lots SET total_spots = ? WHERE id = ?", (total_spots, lot_id))
    conn.commit()
    conn.close()
    return {"ok": True}


# ============ SPOT FUNCTIONS ============

def create_spot(lot_id: int, spot_number: str, spot_type: str = "regular", cx: int = 0, cy: int = 0, width: int = 0, height: int = 0):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO spots (lot_id, spot_number, spot_type, cx, cy, width, height) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (lot_id, spot_number, spot_type, cx, cy, width, height)
    )
    conn.commit()
    spot_id = cur.lastrowid
    
    # Create initial status
    cur.execute(
        "INSERT INTO spot_status (spot_id, status) VALUES (?, ?)",
        (spot_id, "open")
    )
    conn.commit()
    conn.close()
    return {"ok": True, "spot_id": spot_id}


def get_spots_for_lot(lot_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT s.*, ss.status, ss.last_updated, ss.detected_plate
        FROM spots s
        LEFT JOIN spot_status ss ON s.id = ss.spot_id
        WHERE s.lot_id = ?
        ORDER BY s.spot_number
    """, (lot_id,))
    rows = cur.fetchall()
    conn.close()
    return [dict(row) for row in rows]


def update_spot_status(spot_id: int, status: str, detected_plate: str = None):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        UPDATE spot_status 
        SET status = ?, last_updated = CURRENT_TIMESTAMP, detected_plate = ?
        WHERE spot_id = ?
    """, (status, detected_plate, spot_id))
    
    if cur.rowcount == 0:
        cur.execute(
            "INSERT INTO spot_status (spot_id, status, detected_plate) VALUES (?, ?, ?)",
            (spot_id, status, detected_plate)
        )
    
    conn.commit()
    conn.close()
    return {"ok": True}


def bulk_update_spots(lot_id: int, spots_data: list):
    """
    Bulk update spots from AI detection
    spots_data: [{"spot_number": "P1", "status": "open", "cx": 100, ...}, ...]
    """
    conn = get_conn()
    cur = conn.cursor()
    
    for spot in spots_data:
        spot_number = spot.get("spot_number") or spot.get("id")
        
        # Check if spot exists
        cur.execute(
            "SELECT id FROM spots WHERE lot_id = ? AND spot_number = ?",
            (lot_id, spot_number)
        )
        existing = cur.fetchone()
        
        if existing:
            spot_id = existing["id"]
            # Update position if provided
            if "cx" in spot:
                cur.execute("""
                    UPDATE spots SET cx = ?, cy = ?, width = ?, height = ?
                    WHERE id = ?
                """, (spot.get("cx"), spot.get("cy"), 
                      spot.get("w") or spot.get("width", 0), 
                      spot.get("h") or spot.get("height", 0), spot_id))
            
            # Update status
            cur.execute("""
                UPDATE spot_status 
                SET status = ?, last_updated = CURRENT_TIMESTAMP
                WHERE spot_id = ?
            """, (spot.get("status", "unknown"), spot_id))
            
            if cur.rowcount == 0:
                cur.execute(
                    "INSERT INTO spot_status (spot_id, status) VALUES (?, ?)",
                    (spot_id, spot.get("status", "unknown"))
                )
        else:
            # Create new spot
            cur.execute("""
                INSERT INTO spots (lot_id, spot_number, cx, cy, width, height)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (lot_id, spot_number, 
                  spot.get("cx", 0), spot.get("cy", 0), 
                  spot.get("w") or spot.get("width", 0), 
                  spot.get("h") or spot.get("height", 0)))
            spot_id = cur.lastrowid
            
            cur.execute(
                "INSERT INTO spot_status (spot_id, status) VALUES (?, ?)",
                (spot_id, spot.get("status", "unknown"))
            )
    
    conn.commit()
    conn.close()
    return {"ok": True}


# ============ AVAILABILITY FUNCTIONS ============

def get_lot_availability(lot_id: int):
    conn = get_conn()
    cur = conn.cursor()
    
    # Get lot info
    cur.execute("SELECT * FROM lots WHERE id = ?", (lot_id,))
    lot = cur.fetchone()
    if not lot:
        conn.close()
        return None
    
    lot = dict(lot)
    
    # Count spots by status
    cur.execute("""
        SELECT 
            COUNT(*) as total,
            SUM(CASE WHEN ss.status = 'open' THEN 1 ELSE 0 END) as open,
            SUM(CASE WHEN ss.status = 'taken' THEN 1 ELSE 0 END) as taken,
            SUM(CASE WHEN ss.status = 'pending' THEN 1 ELSE 0 END) as pending,
            SUM(CASE WHEN ss.status = 'reserved' THEN 1 ELSE 0 END) as reserved
        FROM spots s
        LEFT JOIN spot_status ss ON s.id = ss.spot_id
        WHERE s.lot_id = ?
    """, (lot_id,))
    counts = cur.fetchone()
    
    conn.close()
    
    total = counts["total"] or lot["total_spots"] or 0
    taken = counts["taken"] or 0
    
    return {
        "lot_id": lot["id"],
        "name": lot["name"],
        "lot_type": lot["lot_type"],
        "is_paid": bool(lot["is_paid"]),
        "hourly_rate": lot["hourly_rate"],
        "total": total,
        "open": counts["open"] or 0,
        "taken": taken,
        "pending": counts["pending"] or 0,
        "reserved": counts["reserved"] or 0,
        "occupancy_percent": round(taken / max(total, 1) * 100, 1)
    }


def get_all_availability():
    lots = get_all_lots()
    result = []
    for lot in lots:
        avail = get_lot_availability(lot["id"])
        if avail:
            result.append(avail)
    return result


def record_availability_snapshot(lot_id: int, total: int, open_spots: int, taken: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO availability_history (lot_id, total_spots, open_spots, taken_spots) VALUES (?, ?, ?, ?)",
        (lot_id, total, open_spots, taken)
    )
    conn.commit()
    conn.close()


def get_availability_history(lot_id: int, hours: int = 24):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT * FROM availability_history 
        WHERE lot_id = ? AND timestamp > datetime('now', ?)
        ORDER BY timestamp DESC
    """, (lot_id, f'-{hours} hours'))
    rows = cur.fetchall()
    conn.close()
    return [dict(row) for row in rows]


# ============ RESERVATION FUNCTIONS ============

def create_reservation(user_id: int, lot_id: int, spot_number: str, photo_url: str = None):
    conn = get_conn()
    cur = conn.cursor()
    
    # Check for existing active reservation
    cur.execute(
        "SELECT id FROM reservations WHERE user_id = ? AND is_active = 1",
        (user_id,)
    )
    if cur.fetchone():
        conn.close()
        return {"ok": False, "message": "You already have an active reservation"}
    
    cur.execute("""
        INSERT INTO reservations (user_id, lot_id, spot_number, photo_url)
        VALUES (?, ?, ?, ?)
    """, (user_id, lot_id, spot_number, photo_url))
    conn.commit()
    reservation_id = cur.lastrowid
    conn.close()
    
    return {"ok": True, "reservation_id": reservation_id}


def get_user_reservation(user_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT r.*, l.name as lot_name, l.lot_type
        FROM reservations r
        JOIN lots l ON r.lot_id = l.id
        WHERE r.user_id = ? AND r.is_active = 1
    """, (user_id,))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def cancel_reservation(reservation_id: int, user_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE reservations SET is_active = 0 WHERE id = ? AND user_id = ?",
        (reservation_id, user_id)
    )
    conn.commit()
    affected = cur.rowcount
    conn.close()
    return {"ok": affected > 0}


# ============ PARKING SESSION FUNCTIONS ============

def start_parking_session(lot_id: int, license_plate: str, user_id: int = None, spot_id: int = None):
    conn = get_conn()
    cur = conn.cursor()
    
    normalized_plate = normalize_plate(license_plate)
    
    cur.execute("""
        INSERT INTO parking_sessions (user_id, lot_id, spot_id, license_plate)
        VALUES (?, ?, ?, ?)
    """, (user_id, lot_id, spot_id, normalized_plate))
    conn.commit()
    session_id = cur.lastrowid
    conn.close()
    
    return {"ok": True, "session_id": session_id}


def end_parking_session(session_id: int):
    conn = get_conn()
    cur = conn.cursor()
    
    # Get session with lot info
    cur.execute("""
        SELECT ps.*, l.hourly_rate 
        FROM parking_sessions ps
        JOIN lots l ON ps.lot_id = l.id
        WHERE ps.id = ?
    """, (session_id,))
    session = cur.fetchone()
    
    if not session:
        conn.close()
        return {"ok": False, "message": "Session not found"}
    
    # Calculate duration and cost
    cur.execute("""
        UPDATE parking_sessions 
        SET exit_time = CURRENT_TIMESTAMP,
            duration_minutes = CAST((julianday(CURRENT_TIMESTAMP) - julianday(entry_time)) * 24 * 60 AS INTEGER),
            amount_due = CAST((julianday(CURRENT_TIMESTAMP) - julianday(entry_time)) * 24 AS REAL) * ?
        WHERE id = ?
    """, (session["hourly_rate"], session_id))
    conn.commit()
    
    # Get updated session
    cur.execute("SELECT * FROM parking_sessions WHERE id = ?", (session_id,))
    updated = cur.fetchone()
    conn.close()
    
    return {
        "ok": True,
        "session_id": session_id,
        "duration_minutes": updated["duration_minutes"],
        "amount_due": round(updated["amount_due"], 2)
    }


def get_active_session(license_plate: str):
    conn = get_conn()
    cur = conn.cursor()
    normalized = normalize_plate(license_plate)
    cur.execute("""
        SELECT ps.*, l.name as lot_name, l.hourly_rate
        FROM parking_sessions ps
        JOIN lots l ON ps.lot_id = l.id
        WHERE ps.license_plate = ? AND ps.exit_time IS NULL
        ORDER BY ps.entry_time DESC
        LIMIT 1
    """, (normalized,))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def mark_session_paid(session_id: int, payment_method: str = "app"):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute(
        "UPDATE parking_sessions SET paid = 1, payment_method = ? WHERE id = ?",
        (payment_method, session_id)
    )
    conn.commit()
    conn.close()
    return {"ok": True}


def save_lot_map(lot_id: int, map_data: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO lot_maps (lot_id, map_data, updated_at)
        VALUES (?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(lot_id) DO UPDATE SET map_data = ?, updated_at = CURRENT_TIMESTAMP
    """, (lot_id, map_data, map_data))
    conn.commit()
    conn.close()


def get_lot_map(lot_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT map_data, updated_at FROM lot_maps WHERE lot_id = ?", (lot_id,))
    row = cur.fetchone()
    conn.close()
    if row:
        return {"map_data": row["map_data"], "updated_at": row["updated_at"]}
    return None


# Initialize database on import
init_db()
