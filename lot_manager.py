"""
Lot Availability Manager
Connects vision.py AI detection to database tracking
"""

import json
import math
import time
from typing import Dict, List, Optional
from datetime import datetime

import numpy as np
from sklearn.cluster import DBSCAN

import db


class LotAvailabilityManager:
    """
    Manages real-time parking lot availability
    Bridges between ParkingAI (vision.py) and database
    """
    
    def __init__(self):
        # Active lot being monitored by camera
        self.active_lot_id: Optional[int] = None
        self.active_lot_name: str = ""
        
        # In-memory cache for fast access
        self._cache: Dict[int, dict] = {}
        self._cache_time: Dict[int, float] = {}
        self._cache_ttl = 5  # seconds
        
        # Event listeners for real-time updates
        self._listeners: List[callable] = []
        
        # Snapshot interval for analytics
        self._snapshot_interval = 300  # 5 minutes
        self._last_snapshot: Dict[int, float] = {}
    
    def set_active_lot(self, lot_id: int):
        """Set which lot the camera is currently monitoring"""
        lot = db.get_lot(lot_id)
        if lot:
            self.active_lot_id = lot_id
            self.active_lot_name = lot["name"]
            return {"ok": True, "lot": lot}
        return {"ok": False, "message": "Lot not found"}
    
    def get_active_lot(self):
        """Get the active lot info"""
        if not self.active_lot_id:
            return None
        return db.get_lot(self.active_lot_id)
    
    def sync_from_vision(self, vision_state: dict, lot_id: int = None):
        """
        Sync spot data from ParkingAI (vision.py) to database
        Called after each frame is processed
        
        vision_state: output from ai.get_state() in vision.py
        {
            "calibrated": bool,
            "spots": [{"id": "P1", "status": "open", "cx": 100, ...}, ...],
            "taken": int,
            "open": int,
            ...
        }
        """
        target_lot = lot_id or self.active_lot_id
        if not target_lot:
            return {"ok": False, "message": "No active lot set. Call set_active_lot() first."}
        
        if not vision_state.get("calibrated"):
            return {"ok": False, "message": "Not calibrated yet"}
        
        spots = vision_state.get("spots", [])
        if not spots:
            return {"ok": False, "message": "No spots detected"}
        
        # Convert vision.py spot format to database format
        spots_data = []
        for spot in spots:
            spots_data.append({
                "spot_number": spot.get("id", f"P{len(spots_data)+1}"),
                "status": spot.get("status", "unknown"),
                "cx": spot.get("cx", 0),
                "cy": spot.get("cy", 0),
                "w": spot.get("w", 0),
                "h": spot.get("h", 0)
            })
        
        # Bulk update to database
        db.bulk_update_spots(target_lot, spots_data)
        
        # Update lot total spots count
        db.update_lot_capacity(target_lot, len(spots))
        
        # Invalidate cache
        self._invalidate_cache(target_lot)
        
        # Check if we should record a snapshot for analytics
        self._maybe_record_snapshot(target_lot, vision_state)
        
        # Notify listeners
        self._notify_listeners(target_lot, vision_state)
        
        # Auto-build map every 30 syncs
        self._sync_count = getattr(self, '_sync_count', 0) + 1
        if self._sync_count % 30 == 0:
            self.build_lot_map(target_lot)

        return {"ok": True, "synced_spots": len(spots_data)}

    def build_lot_map(self, lot_id: int = None):
        """AI builds a normalized top-down (satellite-style) lot layout.

        Takes perspective-distorted camera positions and normalizes them
        into an evenly-spaced grid as if viewed from directly above.
        Uses car sizes at different distances to correct for perspective.
        """
        target_lot = lot_id or self.active_lot_id
        if not target_lot:
            return None

        spots = db.get_spots_for_lot(target_lot)
        if not spots or len(spots) < 2:
            return None

        # Extract positions
        positions = []
        for s in spots:
            cx = s.get("cx", 0)
            cy = s.get("cy", 0)
            if cx and cy:
                positions.append({
                    "spot_number": s.get("spot_number", "?"),
                    "status": s.get("status", "unknown"),
                    "cx": cx, "cy": cy,
                    "w": s.get("width", 60), "h": s.get("height", 40),
                    "is_reserved": bool(s.get("is_reserved", 0)),
                })

        if len(positions) < 2:
            return None

        # --- Cluster into rows by Y position ---
        ys = np.array([[p["cy"]] for p in positions])
        avg_h = np.mean([p["h"] for p in positions])
        clustering = DBSCAN(eps=max(avg_h * 0.8, 20), min_samples=1).fit(ys)

        rows_raw = {}
        for i, label in enumerate(clustering.labels_):
            rows_raw.setdefault(int(label), []).append(positions[i])

        # Sort rows by Y (top=far, bottom=close) and spots by X
        sorted_labels = sorted(rows_raw.keys(),
                               key=lambda l: np.mean([s["cy"] for s in rows_raw[l]]))

        # --- Normalize to top-down grid ---
        # In real life, parking spots are uniform size and evenly spaced.
        # The camera distorts this with perspective. We normalize by:
        # 1. Giving each row uniform vertical spacing
        # 2. Giving each spot within a row uniform horizontal spacing
        # 3. Using a standard spot size for all

        SPOT_W = 55   # normalized spot width (top-down pixels)
        SPOT_H = 90   # normalized spot height
        ROW_GAP = 50  # aisle width between rows
        SPOT_GAP = 6   # gap between spots in a row
        MARGIN = 40

        sorted_rows = []
        max_spots_in_row = max(len(rows_raw[l]) for l in sorted_labels)

        for row_idx, label in enumerate(sorted_labels):
            raw_spots = sorted(rows_raw[label], key=lambda s: s["cx"])

            # Normalized Y: each row is evenly spaced
            norm_y = MARGIN + row_idx * (SPOT_H + ROW_GAP)

            row_spots = []
            for spot_idx, s in enumerate(raw_spots):
                # Normalized X: evenly spaced within the row
                norm_x = MARGIN + spot_idx * (SPOT_W + SPOT_GAP)
                row_spots.append({
                    "spot_number": s["spot_number"],
                    "status": s["status"],
                    "is_reserved": s["is_reserved"],
                    "x": norm_x,
                    "y": norm_y,
                    "w": SPOT_W,
                    "h": SPOT_H,
                    # Keep originals for reference
                    "raw_cx": s["cx"],
                    "raw_cy": s["cy"],
                })

            sorted_rows.append({
                "row_id": row_idx,
                "row_label": chr(65 + row_idx),  # A, B, C, ...
                "spots": row_spots,
            })

        # Compute aisles (between each row)
        aisles = []
        for i in range(len(sorted_rows) - 1):
            row_bottom = sorted_rows[i]["spots"][0]["y"] + SPOT_H
            next_row_top = sorted_rows[i + 1]["spots"][0]["y"]
            aisles.append({
                "between_rows": [i, i + 1],
                "y": (row_bottom + next_row_top) / 2,
                "height": ROW_GAP,
            })

        # Compute total bounds
        total_w = MARGIN * 2 + max_spots_in_row * (SPOT_W + SPOT_GAP) - SPOT_GAP
        total_h = MARGIN * 2 + len(sorted_rows) * SPOT_H + (len(sorted_rows) - 1) * ROW_GAP

        # Entrance at bottom center
        entrance = {
            "side": "bottom",
            "x": total_w / 2,
            "y": total_h,
            "width": SPOT_W * 2,
        }

        lot_map = {
            "lot_id": target_lot,
            "rows": sorted_rows,
            "aisles": aisles,
            "bounds": {"width": round(total_w), "height": round(total_h)},
            "entrance": entrance,
            "total_spots": sum(len(r["spots"]) for r in sorted_rows),
            "spot_size": {"w": SPOT_W, "h": SPOT_H},
        }

        db.save_lot_map(target_lot, json.dumps(lot_map))
        return lot_map


    def get_availability(self, lot_id: int = None) -> Optional[dict]:
        """Get current availability for a lot"""
        target_lot = lot_id or self.active_lot_id
        if not target_lot:
            return None
        
        # Check cache
        if self._is_cache_valid(target_lot):
            return self._cache[target_lot]
        
        # Get from database
        avail = db.get_lot_availability(target_lot)
        if avail:
            self._cache[target_lot] = avail
            self._cache_time[target_lot] = time.time()
        
        return avail
    
    def get_all_availability(self) -> List[dict]:
        """Get availability for all lots"""
        return db.get_all_availability()
    
    def get_spots(self, lot_id: int = None) -> List[dict]:
        """Get all spots with status for a lot"""
        target_lot = lot_id or self.active_lot_id
        if not target_lot:
            return []
        return db.get_spots_for_lot(target_lot)
    
    def get_lots_for_permit(self, permit_type: str) -> List[dict]:
        """Get lots that a permit type can access"""
        # Define permit access rules (customize for your campus)
        access_map = {
            "commuter": ["commuter", "visitor", "paid"],
            "resident": ["resident", "commuter", "visitor", "paid"],
            "faculty": ["faculty", "commuter", "visitor", "paid"],
            "visitor": ["visitor", "paid"],
        }
        
        allowed_types = access_map.get(permit_type.lower(), ["visitor", "paid"])
        
        lots = db.get_all_lots()
        return [lot for lot in lots if lot["lot_type"] in allowed_types]
    
    def check_permit_allowed(self, permit_type: str, lot_id: int) -> dict:
        """Check if a permit type is allowed in a specific lot"""
        lot = db.get_lot(lot_id)
        if not lot:
            return {"allowed": False, "reason": "Lot not found"}
        
        allowed_lots = self.get_lots_for_permit(permit_type)
        allowed_ids = [l["id"] for l in allowed_lots]
        
        if lot_id in allowed_ids:
            return {
                "allowed": True,
                "lot_name": lot["name"],
                "lot_type": lot["lot_type"],
                "permit_type": permit_type
            }
        else:
            return {
                "allowed": False,
                "reason": f"{permit_type.capitalize()} permits cannot park in {lot['name']} ({lot['lot_type']} lot)",
                "lot_name": lot["name"],
                "lot_type": lot["lot_type"],
                "permit_type": permit_type
            }
    
    def find_open_spot(self, lot_id: int = None) -> Optional[dict]:
        """Find the first available open spot"""
        target_lot = lot_id or self.active_lot_id
        if not target_lot:
            return None
        
        spots = db.get_spots_for_lot(target_lot)
        for spot in spots:
            if spot.get("status") == "open" and not spot.get("is_reserved"):
                return spot
        return None
    
    def find_best_spot(self, lot_id: int = None, preference: str = "nearest_exit") -> Optional[dict]:
        """Find the best available spot based on preference"""
        target_lot = lot_id or self.active_lot_id
        if not target_lot:
            return None
        
        spots = db.get_spots_for_lot(target_lot)
        open_spots = [s for s in spots if s.get("status") == "open" and not s.get("is_reserved")]
        
        if not open_spots:
            return None
        
        # Sort by preference (can be expanded)
        if preference == "nearest_exit":
            # Assume lower cx = closer to exit (customize as needed)
            open_spots.sort(key=lambda s: s.get("cx", 9999))
        elif preference == "nearest_entrance":
            open_spots.sort(key=lambda s: -s.get("cx", 0))
        
        return open_spots[0] if open_spots else None

    @staticmethod
    def _haversine(lat1, lon1, lat2, lon2):
        """Distance in meters between two GPS coordinates."""
        R = 6371000
        dlat = math.radians(lat2 - lat1)
        dlon = math.radians(lon2 - lon1)
        a = (math.sin(dlat / 2) ** 2 +
             math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) *
             math.sin(dlon / 2) ** 2)
        return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

    def find_nearest_spot(self, user_lat: float, user_lon: float) -> Optional[dict]:
        """Find the nearest open spot across all lots based on user GPS position.

        Sorts lots by distance to user, then picks the first open spot
        in the nearest lot that has availability.
        """
        all_lots = db.get_all_lots()

        # Sort lots by distance to user
        lots_with_dist = []
        for lot in all_lots:
            if not lot.get("latitude") or not lot.get("longitude"):
                continue
            dist = self._haversine(user_lat, user_lon, lot["latitude"], lot["longitude"])
            lots_with_dist.append((dist, lot))

        lots_with_dist.sort(key=lambda x: x[0])

        # Find the first open spot in the nearest lots
        for dist, lot in lots_with_dist:
            spots = db.get_spots_for_lot(lot["id"])
            open_spots = [s for s in spots if s.get("status") == "open" and not s.get("is_reserved")]
            if open_spots:
                spot = open_spots[0]
                return {
                    "spot": spot,
                    "lot": lot,
                    "distance_m": round(dist),
                    "lot_name": lot["name"],
                    "lot_address": lot.get("address", ""),
                    "lot_lat": lot["latitude"],
                    "lot_lon": lot["longitude"],
                }

        return None

    def get_lots_by_distance(self, user_lat: float, user_lon: float) -> List[dict]:
        """Return all lots sorted by distance with availability info."""
        all_lots = db.get_all_lots()
        result = []

        for lot in all_lots:
            if not lot.get("latitude") or not lot.get("longitude"):
                continue
            dist = self._haversine(user_lat, user_lon, lot["latitude"], lot["longitude"])
            avail = db.get_lot_availability(lot["id"])
            result.append({
                "lot": lot,
                "distance_m": round(dist),
                "open": avail.get("open", 0) if avail else 0,
                "taken": avail.get("taken", 0) if avail else 0,
                "total": avail.get("total", 0) if avail else 0,
            })

        result.sort(key=lambda x: x["distance_m"])
        return result

    def get_spot_by_number(self, spot_number: str, lot_id: int = None) -> Optional[dict]:
        """Get a specific spot by its number"""
        target_lot = lot_id or self.active_lot_id
        if not target_lot:
            return None
        
        spots = db.get_spots_for_lot(target_lot)
        for spot in spots:
            if spot.get("spot_number") == spot_number:
                return spot
        return None
    
    # ============ RESERVATION METHODS ============
    
    def reserve_spot(self, user_id: int, lot_id: int, spot_number: str, photo_url: str = None) -> dict:
        """Reserve a spot for a user"""
        # Check if spot exists and is available
        spot = self.get_spot_by_number(spot_number, lot_id)
        if not spot:
            return {"ok": False, "message": "Spot not found"}
        
        if spot.get("status") == "taken":
            return {"ok": False, "message": "Spot is currently occupied"}
        
        if spot.get("is_reserved"):
            return {"ok": False, "message": "Spot is already reserved"}
        
        # Create reservation
        result = db.create_reservation(user_id, lot_id, spot_number, photo_url)
        
        if result["ok"]:
            # Update spot status
            db.update_spot_status(spot["id"], "reserved")
            self._invalidate_cache(lot_id)
        
        return result
    
    def get_reservation(self, user_id: int) -> Optional[dict]:
        """Get user's active reservation"""
        return db.get_user_reservation(user_id)
    
    def cancel_reservation(self, reservation_id: int, user_id: int) -> dict:
        """Cancel a reservation"""
        reservation = db.get_user_reservation(user_id)
        if not reservation or reservation["id"] != reservation_id:
            return {"ok": False, "message": "Reservation not found"}
        
        result = db.cancel_reservation(reservation_id, user_id)
        
        if result["ok"]:
            # Update spot status back to open
            spot = self.get_spot_by_number(reservation["spot_number"], reservation["lot_id"])
            if spot:
                db.update_spot_status(spot["id"], "open")
                self._invalidate_cache(reservation["lot_id"])
        
        return result
    
    # ============ PAID PARKING METHODS ============
    
    def enter_paid_lot(self, lot_id: int, license_plate: str, user_id: int = None) -> dict:
        """Record entry to a paid parking lot"""
        lot = db.get_lot(lot_id)
        if not lot:
            return {"ok": False, "message": "Lot not found"}
        
        if not lot.get("is_paid"):
            return {"ok": False, "message": "This is not a paid lot"}
        
        # Check for existing session
        existing = db.get_active_session(license_plate)
        if existing:
            return {
                "ok": False, 
                "message": "Already have active session",
                "session": existing
            }
        
        result = db.start_parking_session(lot_id, license_plate, user_id)
        
        if result["ok"]:
            return {
                "ok": True,
                "session_id": result["session_id"],
                "lot_name": lot["name"],
                "hourly_rate": lot["hourly_rate"],
                "message": f"Started parking at {lot['name']} - ${lot['hourly_rate']}/hr"
            }
        
        return result
    
    def exit_paid_lot(self, license_plate: str) -> dict:
        """Record exit from a paid parking lot"""
        session = db.get_active_session(license_plate)
        if not session:
            return {"ok": False, "message": "No active parking session found"}
        
        result = db.end_parking_session(session["id"])
        
        if result["ok"]:
            return {
                "ok": True,
                "session_id": result["session_id"],
                "lot_name": session["lot_name"],
                "duration_minutes": result["duration_minutes"],
                "amount_due": result["amount_due"],
                "message": f"Parking at {session['lot_name']}: {result['duration_minutes']} min = ${result['amount_due']:.2f}"
            }
        
        return result
    
    def pay_session(self, session_id: int, payment_method: str = "app") -> dict:
        """Mark a parking session as paid"""
        return db.mark_session_paid(session_id, payment_method)
    
    def get_active_session(self, license_plate: str) -> Optional[dict]:
        """Get active parking session for a plate"""
        return db.get_active_session(license_plate)
    
    # ============ ANALYTICS METHODS ============
    
    def get_history(self, lot_id: int, hours: int = 24) -> List[dict]:
        """Get availability history for analytics"""
        return db.get_availability_history(lot_id, hours)
    
    def get_peak_hours(self, lot_id: int) -> dict:
        """Analyze peak hours from history"""
        history = self.get_history(lot_id, 168)  # 1 week
        
        if not history:
            return {"ok": False, "message": "No history data"}
        
        # Group by hour of day
        hour_totals = {}
        hour_counts = {}
        
        for record in history:
            try:
                ts = datetime.fromisoformat(record["timestamp"])
                hour = ts.hour
                occupancy = record["taken_spots"] / max(record["total_spots"], 1) * 100
                
                hour_totals[hour] = hour_totals.get(hour, 0) + occupancy
                hour_counts[hour] = hour_counts.get(hour, 0) + 1
            except:
                continue
        
        # Calculate averages
        hour_averages = {}
        for hour in hour_totals:
            hour_averages[hour] = round(hour_totals[hour] / hour_counts[hour], 1)
        
        # Find peak hours
        if hour_averages:
            peak_hour = max(hour_averages, key=hour_averages.get)
            quiet_hour = min(hour_averages, key=hour_averages.get)
            
            return {
                "ok": True,
                "peak_hour": peak_hour,
                "peak_occupancy": hour_averages[peak_hour],
                "quiet_hour": quiet_hour,
                "quiet_occupancy": hour_averages[quiet_hour],
                "hourly_averages": hour_averages
            }
        
        return {"ok": False, "message": "Insufficient data"}
    
    # ============ EVENT LISTENER METHODS ============
    
    def add_listener(self, callback: callable):
        """Add a listener for real-time updates"""
        self._listeners.append(callback)
    
    def remove_listener(self, callback: callable):
        """Remove a listener"""
        if callback in self._listeners:
            self._listeners.remove(callback)
    
    def _notify_listeners(self, lot_id: int, state: dict):
        """Notify all listeners of state change"""
        for listener in self._listeners:
            try:
                listener(lot_id, state)
            except Exception as e:
                print(f"Listener error: {e}")
    
    # ============ CACHE METHODS ============
    
    def _is_cache_valid(self, lot_id: int) -> bool:
        if lot_id not in self._cache:
            return False
        if lot_id not in self._cache_time:
            return False
        return time.time() - self._cache_time[lot_id] < self._cache_ttl
    
    def _invalidate_cache(self, lot_id: int):
        if lot_id in self._cache:
            del self._cache[lot_id]
        if lot_id in self._cache_time:
            del self._cache_time[lot_id]
    
    # ============ SNAPSHOT METHODS ============
    
    def _maybe_record_snapshot(self, lot_id: int, state: dict):
        """Record a snapshot if enough time has passed"""
        now = time.time()
        last = self._last_snapshot.get(lot_id, 0)
        
        if now - last >= self._snapshot_interval:
            db.record_availability_snapshot(
                lot_id,
                state.get("total", 0),
                state.get("open", 0),
                state.get("taken", 0)
            )
            self._last_snapshot[lot_id] = now


# Global instance - import this in server.py
lot_manager = LotAvailabilityManager()
