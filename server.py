"""
Sightline Server
Main server with lot availability APIs
"""

import asyncio
import os
import ssl
from pathlib import Path

import cv2
import numpy as np
from aiohttp import web, WSMsgType

from vision import ParkingAI
from lot_manager import lot_manager
from auth import create_session, delete_session, current_user, require_user
import db


BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"
CERT_DIR = BASE_DIR / "certs"

# Ensure directories exist
STATIC_DIR.mkdir(exist_ok=True)
CERT_DIR.mkdir(exist_ok=True)

ai = ParkingAI()
last_frame = None
state_clients = set()

# Auto-set the first lot as active so camera data syncs to the DB
_lots = db.get_all_lots()
if _lots:
    lot_manager.set_active_lot(_lots[0]["id"])
    print(f"Active lot: {_lots[0]['name']} (id={_lots[0]['id']})")


# ============ STATIC FILE HANDLERS ============

async def index(request):
    return web.FileResponse(STATIC_DIR / "phone.html")

async def login_page(request):
    return web.FileResponse(STATIC_DIR / "login.html")

async def signup_page(request):
    return web.FileResponse(STATIC_DIR / "signup.html")

async def app_page(request):
    return web.FileResponse(STATIC_DIR / "app.html")

async def profile_page(request):
    return web.FileResponse(STATIC_DIR / "profile.html")

async def lots_page(request):
    return web.FileResponse(STATIC_DIR / "lots.html")

async def map_page(request):
    return web.FileResponse(STATIC_DIR / "map.html")

async def manifest(request):
    return web.FileResponse(STATIC_DIR / "manifest.json")

async def service_worker(request):
    return web.FileResponse(STATIC_DIR / "sw.js")


# ============ HEALTH & STATE ============

async def health(request):
    return web.json_response({"ok": True, "state": ai.get_state()})

async def api_state(request):
    return web.json_response(ai.get_state())


# ============ AI VISION ENDPOINTS ============

async def api_reset(request):
    global last_frame
    ai.reset()
    last_frame = None
    await broadcast_state()
    return web.json_response({"ok": True, "message": "Reset complete.", "state": ai.get_state()})


async def api_calibrate(request):
    global last_frame
    if last_frame is None:
        return web.json_response(
            {"ok": False, "message": "No frame received yet from camera."},
            status=400,
        )

    result = ai.calibrate(last_frame)
    
    # Sync to lot database if a lot is active
    if result.get("ok") and lot_manager.active_lot_id:
        lot_manager.sync_from_vision(ai.get_state())
    
    await broadcast_state()
    return web.json_response({**result, "state": ai.get_state()})


async def api_frame(request):
    global last_frame

    try:
        body = await request.read()
        if not body:
            return web.json_response({"ok": False, "message": "Empty image body."}, status=400)

        arr = np.frombuffer(body, dtype=np.uint8)
        frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)

        if frame is None:
            return web.json_response({"ok": False, "message": "Could not decode image."}, status=400)

        last_frame = frame
        state = ai.process_frame(frame)
        
        # Sync to lot database if calibrated and lot is active
        if state.get("calibrated") and lot_manager.active_lot_id:
            lot_manager.sync_from_vision(state)
        
        await broadcast_state()

        return web.json_response({"ok": True, "state": state})

    except Exception as e:
        return web.json_response({"ok": False, "message": str(e)}, status=500)


# ============ WEBSOCKET ============

async def ws_state(request):
    ws = web.WebSocketResponse(heartbeat=25)
    await ws.prepare(request)

    state_clients.add(ws)
    await ws.send_json(ai.get_state())

    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                if msg.data == "ping":
                    await ws.send_str("pong")
            elif msg.type == WSMsgType.ERROR:
                break
    finally:
        state_clients.discard(ws)

    return ws


async def broadcast_state():
    if not state_clients:
        return

    dead = []
    payload = ai.get_state()
    
    # Add lot availability if active
    if lot_manager.active_lot_id:
        payload["lot"] = lot_manager.get_availability()

    for ws in list(state_clients):
        try:
            await ws.send_json(payload)
        except Exception:
            dead.append(ws)

    for ws in dead:
        state_clients.discard(ws)


# ============ AUTH ENDPOINTS ============

async def api_signup(request):
    try:
        data = await request.json()
        name = data.get("name", "").strip()
        email = data.get("email", "").strip()
        password = data.get("password", "").strip()

        if not name or not email or not password:
            return web.json_response({"ok": False, "message": "All fields required."})

        result = db.create_user(name, email, password)

        if result["ok"]:
            token = create_session(result["user_id"])
            response = web.json_response({"ok": True, "redirect": "/profile"})
            response.set_cookie("session_token", token, httponly=True, max_age=86400 * 30)
            return response

        return web.json_response(result)

    except Exception as e:
        return web.json_response({"ok": False, "message": str(e)})


async def api_login(request):
    try:
        data = await request.json()
        email = data.get("email", "").strip()
        password = data.get("password", "").strip()

        user = db.authenticate_user(email, password)

        if not user:
            return web.json_response({"ok": False, "message": "Invalid email or password."})

        token = create_session(user["id"])
        response = web.json_response({"ok": True, "redirect": "/app"})
        response.set_cookie("session_token", token, httponly=True, max_age=86400 * 30)
        return response

    except Exception as e:
        return web.json_response({"ok": False, "message": str(e)})


async def api_logout(request):
    token = request.cookies.get("session_token")
    if token:
        delete_session(token)

    response = web.json_response({"ok": True})
    response.del_cookie("session_token")
    return response


async def api_me(request):
    user = current_user(request)
    if not user:
        return web.json_response({"ok": False, "message": "Not logged in."})

    vehicle = db.get_vehicle(user["id"])
    reservation = lot_manager.get_reservation(user["id"])

    return web.json_response({
        "ok": True,
        "user": user,
        "vehicle": vehicle,
        "reservation": reservation
    })


async def api_vehicle(request):
    user = current_user(request)
    if not user:
        return web.json_response({"ok": False, "message": "Not logged in."}, status=401)

    try:
        data = await request.json()
        result = db.upsert_vehicle(
            user["id"],
            data.get("license_plate", ""),
            data.get("car_type", ""),
            data.get("car_color", ""),
            data.get("car_make", ""),
            data.get("permit_type", "commuter")
        )
        return web.json_response({**result, "message": "Vehicle saved."})
    except Exception as e:
        return web.json_response({"ok": False, "message": str(e)})


# ============ LOT AVAILABILITY ENDPOINTS ============

async def api_lots(request):
    """Get all parking lots"""
    lots = db.get_all_lots()
    return web.json_response({"ok": True, "lots": lots})


async def api_lot_detail(request):
    """Get details for a specific lot"""
    lot_id = int(request.match_info["lot_id"])
    lot = db.get_lot(lot_id)
    
    if not lot:
        return web.json_response({"ok": False, "message": "Lot not found"}, status=404)
    
    availability = lot_manager.get_availability(lot_id)
    spots = lot_manager.get_spots(lot_id)
    
    return web.json_response({
        "ok": True,
        "lot": lot,
        "availability": availability,
        "spots": spots
    })


async def api_lot_availability(request):
    """Get real-time availability for a lot"""
    lot_id = int(request.match_info["lot_id"])
    availability = lot_manager.get_availability(lot_id)
    
    if not availability:
        return web.json_response({"ok": False, "message": "Lot not found"}, status=404)
    
    return web.json_response({"ok": True, "availability": availability})


async def api_all_availability(request):
    """Get availability for all lots"""
    availability = lot_manager.get_all_availability()
    return web.json_response({"ok": True, "lots": availability})


async def api_set_active_lot(request):
    """Set the active lot for camera monitoring"""
    try:
        data = await request.json()
        lot_id = data.get("lot_id")
        
        if not lot_id:
            return web.json_response({"ok": False, "message": "lot_id required"})
        
        result = lot_manager.set_active_lot(lot_id)
        return web.json_response(result)
    except Exception as e:
        return web.json_response({"ok": False, "message": str(e)})


async def api_lots_for_permit(request):
    """Get lots accessible by a permit type"""
    permit_type = request.match_info["permit_type"]
    lots = lot_manager.get_lots_for_permit(permit_type)
    
    # Add availability to each lot
    for lot in lots:
        avail = lot_manager.get_availability(lot["id"])
        if avail:
            lot["availability"] = avail
    
    return web.json_response({"ok": True, "permit_type": permit_type, "lots": lots})


async def api_check_permit(request):
    """Check if user's permit is valid for a lot"""
    user = current_user(request)
    if not user:
        return web.json_response({"ok": False, "message": "Not logged in"}, status=401)
    
    try:
        data = await request.json()
        lot_id = data.get("lot_id") or lot_manager.active_lot_id
        
        if not lot_id:
            return web.json_response({"ok": False, "message": "No lot specified"})
        
        vehicle = db.get_vehicle(user["id"])
        if not vehicle:
            return web.json_response({"ok": False, "message": "No vehicle registered"})
        
        result = lot_manager.check_permit_allowed(vehicle["permit_type"], lot_id)
        result["user_permit"] = vehicle["permit_type"]
        result["license_plate"] = vehicle["license_plate"]
        
        return web.json_response({"ok": True, **result})
    except Exception as e:
        return web.json_response({"ok": False, "message": str(e)})


async def api_find_spot(request):
    """Find an available spot — nearest to user if location provided."""
    lat = request.query.get("lat")
    lon = request.query.get("lon")

    if lat and lon:
        result = lot_manager.find_nearest_spot(float(lat), float(lon))
        if result:
            return web.json_response({"ok": True, **result})
        return web.json_response({"ok": False, "message": "No open spots available nearby"})

    lot_id = request.query.get("lot_id")
    if lot_id:
        lot_id = int(lot_id)

    spot = lot_manager.find_open_spot(lot_id)

    if spot:
        return web.json_response({"ok": True, "spot": spot})
    else:
        return web.json_response({"ok": False, "message": "No open spots available"})


async def api_lots_nearby(request):
    """Get lots sorted by distance to user."""
    lat = request.query.get("lat")
    lon = request.query.get("lon")
    if not lat or not lon:
        return web.json_response({"ok": False, "message": "lat and lon required"})

    lots = lot_manager.get_lots_by_distance(float(lat), float(lon))
    return web.json_response({"ok": True, "lots": lots})


# ============ LOT MAP ENDPOINTS ============

async def api_lot_map(request):
    """Get the AI-generated map for a lot."""
    lot_id = int(request.match_info["lot_id"])
    map_data = db.get_lot_map(lot_id)
    if map_data:
        import json
        return web.json_response({"ok": True, "map": json.loads(map_data["map_data"]), "updated_at": map_data["updated_at"]})

    # Try building it on the fly
    lot_map = lot_manager.build_lot_map(lot_id)
    if lot_map:
        return web.json_response({"ok": True, "map": lot_map, "updated_at": None})

    return web.json_response({"ok": False, "message": "No map data yet. Camera needs to detect spots first."})


async def api_build_lot_map(request):
    """Force rebuild the map for a lot."""
    lot_id = int(request.match_info["lot_id"])
    lot_map = lot_manager.build_lot_map(lot_id)
    if lot_map:
        return web.json_response({"ok": True, "map": lot_map})
    return web.json_response({"ok": False, "message": "Not enough spot data to build map."})


# ============ RESERVATION ENDPOINTS ============

async def api_reserve_spot(request):
    """Reserve a parking spot"""
    user = current_user(request)
    if not user:
        return web.json_response({"ok": False, "message": "Not logged in"}, status=401)
    
    try:
        data = await request.json()
        lot_id = data.get("lot_id")
        spot_number = data.get("spot_number")
        photo_url = data.get("photo_url")
        
        if not lot_id or not spot_number:
            return web.json_response({"ok": False, "message": "lot_id and spot_number required"})
        
        result = lot_manager.reserve_spot(user["id"], lot_id, spot_number, photo_url)
        return web.json_response(result)
    except Exception as e:
        return web.json_response({"ok": False, "message": str(e)})


async def api_my_reservation(request):
    """Get user's current reservation"""
    user = current_user(request)
    if not user:
        return web.json_response({"ok": False, "message": "Not logged in"}, status=401)
    
    reservation = lot_manager.get_reservation(user["id"])
    return web.json_response({"ok": True, "reservation": reservation})


async def api_cancel_reservation(request):
    """Cancel a reservation"""
    user = current_user(request)
    if not user:
        return web.json_response({"ok": False, "message": "Not logged in"}, status=401)
    
    try:
        data = await request.json()
        reservation_id = data.get("reservation_id")
        
        if not reservation_id:
            return web.json_response({"ok": False, "message": "reservation_id required"})
        
        result = lot_manager.cancel_reservation(reservation_id, user["id"])
        return web.json_response(result)
    except Exception as e:
        return web.json_response({"ok": False, "message": str(e)})


# ============ PAID PARKING ENDPOINTS ============

async def api_enter_lot(request):
    """Record entry to a paid lot"""
    try:
        data = await request.json()
        lot_id = data.get("lot_id")
        license_plate = data.get("license_plate")
        
        if not lot_id or not license_plate:
            return web.json_response({"ok": False, "message": "lot_id and license_plate required"})
        
        user = current_user(request)
        user_id = user["id"] if user else None
        
        result = lot_manager.enter_paid_lot(lot_id, license_plate, user_id)
        return web.json_response(result)
    except Exception as e:
        return web.json_response({"ok": False, "message": str(e)})


async def api_exit_lot(request):
    """Record exit from a paid lot"""
    try:
        data = await request.json()
        license_plate = data.get("license_plate")
        
        if not license_plate:
            return web.json_response({"ok": False, "message": "license_plate required"})
        
        result = lot_manager.exit_paid_lot(license_plate)
        return web.json_response(result)
    except Exception as e:
        return web.json_response({"ok": False, "message": str(e)})


async def api_pay_session(request):
    """Pay for a parking session"""
    try:
        data = await request.json()
        session_id = data.get("session_id")
        payment_method = data.get("payment_method", "app")
        
        if not session_id:
            return web.json_response({"ok": False, "message": "session_id required"})
        
        result = lot_manager.pay_session(session_id, payment_method)
        return web.json_response(result)
    except Exception as e:
        return web.json_response({"ok": False, "message": str(e)})


async def api_active_session(request):
    """Get active parking session"""
    license_plate = request.query.get("license_plate")
    
    if not license_plate:
        user = current_user(request)
        if user:
            vehicle = db.get_vehicle(user["id"])
            if vehicle:
                license_plate = vehicle["license_plate"]
    
    if not license_plate:
        return web.json_response({"ok": False, "message": "license_plate required"})
    
    session = lot_manager.get_active_session(license_plate)
    return web.json_response({"ok": True, "session": session})


# ============ ANALYTICS ENDPOINTS ============

async def api_lot_history(request):
    """Get availability history for a lot"""
    lot_id = int(request.match_info["lot_id"])
    hours = int(request.query.get("hours", 24))
    
    history = lot_manager.get_history(lot_id, hours)
    return web.json_response({"ok": True, "history": history})


async def api_lot_peak_hours(request):
    """Get peak hours analysis for a lot"""
    lot_id = int(request.match_info["lot_id"])
    
    result = lot_manager.get_peak_hours(lot_id)
    return web.json_response(result)


# ============ APP SETUP ============

async def on_startup(app):
    print("\n" + "=" * 50)
    print("  SIGHTLINE SERVER")
    print("=" * 50)
    print("\nLot Availability System Ready")
    print(f"Active lots: {len(db.get_all_lots())}")
    print("\nWaiting for camera frames...")


async def on_shutdown(app):
    for ws in list(state_clients):
        await ws.close()


def create_app():
    app = web.Application(client_max_size=10 * 1024 * 1024)
    
    # Static pages
    app.router.add_get("/", index)
    app.router.add_get("/login", login_page)
    app.router.add_get("/signup", signup_page)
    app.router.add_get("/app", app_page)
    app.router.add_get("/profile", profile_page)
    app.router.add_get("/lots", lots_page)
    app.router.add_get("/manifest.json", manifest)
    app.router.add_get("/sw.js", service_worker)

    # Health & state
    app.router.add_get("/health", health)
    app.router.add_get("/api/state", api_state)
    
    # Vision AI
    app.router.add_post("/api/frame", api_frame)
    app.router.add_post("/api/calibrate", api_calibrate)
    app.router.add_post("/api/reset", api_reset)
    app.router.add_get("/ws/state", ws_state)
    
    # Auth
    app.router.add_post("/api/signup", api_signup)
    app.router.add_post("/api/login", api_login)
    app.router.add_post("/api/logout", api_logout)
    app.router.add_get("/api/me", api_me)
    app.router.add_post("/api/vehicle", api_vehicle)
    
    # Lot availability
    app.router.add_get("/api/lots", api_lots)
    app.router.add_get("/api/lots/{lot_id}", api_lot_detail)
    app.router.add_get("/api/lots/{lot_id}/availability", api_lot_availability)
    app.router.add_get("/api/availability", api_all_availability)
    app.router.add_post("/api/lots/active", api_set_active_lot)
    app.router.add_get("/api/lots/permit/{permit_type}", api_lots_for_permit)
    app.router.add_post("/api/check-permit", api_check_permit)
    app.router.add_get("/api/find-spot", api_find_spot)
    app.router.add_get("/api/lots/nearby", api_lots_nearby)
    app.router.add_get("/api/lots/{lot_id}/map", api_lot_map)
    app.router.add_post("/api/lots/{lot_id}/map/build", api_build_lot_map)
    app.router.add_get("/map", map_page)
    
    # Reservations
    app.router.add_post("/api/reserve", api_reserve_spot)
    app.router.add_get("/api/reservation", api_my_reservation)
    app.router.add_post("/api/reservation/cancel", api_cancel_reservation)
    
    # Paid parking
    app.router.add_post("/api/parking/enter", api_enter_lot)
    app.router.add_post("/api/parking/exit", api_exit_lot)
    app.router.add_post("/api/parking/pay", api_pay_session)
    app.router.add_get("/api/parking/session", api_active_session)
    
    # Analytics
    app.router.add_get("/api/lots/{lot_id}/history", api_lot_history)
    app.router.add_get("/api/lots/{lot_id}/peak-hours", api_lot_peak_hours)

    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)
    
    return app


def get_ssl_context():
    cert_file = CERT_DIR / "cert.pem"
    key_file = CERT_DIR / "key.pem"

    if cert_file.exists() and key_file.exists():
        ssl_context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ssl_context.load_cert_chain(str(cert_file), str(key_file))
        return ssl_context

    return None


if __name__ == "__main__":
    app = create_app()
    ssl_context = get_ssl_context()

    host = "0.0.0.0"
    port = 8443 if ssl_context else 8080

    print(f"\nServer URL: {'https' if ssl_context else 'http'}://<YOUR-MAC-IP>:{port}")
    print("Open that URL on your iPhone Safari.\n")

    web.run_app(app, host=host, port=port, ssl_context=ssl_context)
