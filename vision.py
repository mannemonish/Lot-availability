import time
from collections import deque

import numpy as np
from ultralytics import YOLO


class ParkingSpot:
    next_id = 1

    def __init__(self, cx, cy, w, h, taken=False):
        self.id = f"P{ParkingSpot.next_id}"
        ParkingSpot.next_id += 1
        self.cx = int(cx)
        self.cy = int(cy)
        self.w = int(w)
        self.h = int(h)
        self.taken = taken
        self.pending = False
        self.pending_start = 0.0
        self.last_seen = time.time()
        self.history = deque(maxlen=40)

    @property
    def bbox(self):
        return (
            self.cx - self.w // 2,
            self.cy - self.h // 2,
            self.cx + self.w // 2,
            self.cy + self.h // 2,
        )


class ParkingAI:
    MATCH_MAX_DIST = 150
    SPOT_GRACE_PERIOD = 8.0

    def __init__(self, model_name="yolov8n.pt"):
        print("Loading model...")
        self.model = YOLO(model_name)
        print("Model ready.")

        self.spots = []
        self.cars = []
        self.calibrated = False
        self.frame_count = 0
        self.last_events = []

    def detect_cars(self, frame):
        results = self.model(frame, verbose=False, conf=0.55)
        self.cars = []

        for r in results:
            for box in r.boxes:
                cls_id = int(box.cls[0])
                if cls_id in [2, 5, 7]:  # car, bus, truck
                    self.cars.append([int(v) for v in box.xyxy[0].tolist()])

        return self.cars

    def _compute_current_spots(self, frame):
        """Build spot list from YOLO car detections only."""
        current = []

        for car in self.cars:
            cx = (car[0] + car[2]) / 2
            cy = (car[1] + car[3]) / 2
            cw = car[2] - car[0] + 10
            ch = car[3] - car[1] + 10
            current.append({"cx": cx, "cy": cy, "w": cw, "h": ch, "taken": True})

        return current

    def _match_and_update_spots(self, current_spots_data):
        """Match current detections to tracked spots.

        - Detected cars update existing spots or create new ones (taken).
        - Previously known spots with no matching car become open over time.
        - Spots that stay unmatched beyond the grace period are removed.
        """
        now = time.time()
        matched_old = set()
        matched_new = set()
        updated = []

        pairs = []
        for i, ns in enumerate(current_spots_data):
            for j, old in enumerate(self.spots):
                dist = ((ns["cx"] - old.cx) ** 2 + (ns["cy"] - old.cy) ** 2) ** 0.5
                pairs.append((dist, i, j))
        pairs.sort()

        for dist, ni, oi in pairs:
            if ni in matched_new or oi in matched_old:
                continue
            if dist > self.MATCH_MAX_DIST:
                break

            ns = current_spots_data[ni]
            spot = self.spots[oi]

            spot.cx = int(ns["cx"])
            spot.cy = int(ns["cy"])
            spot.w = int(ns["w"])
            spot.h = int(ns["h"])
            spot.last_seen = now

            spot.history.append(True)
            self._evaluate_status(spot)

            updated.append(spot)
            matched_new.add(ni)
            matched_old.add(oi)

        for j, spot in enumerate(self.spots):
            if j not in matched_old:
                if now - spot.last_seen < self.SPOT_GRACE_PERIOD:
                    spot.history.append(False)
                    self._evaluate_status(spot)
                    updated.append(spot)

        for i, ns in enumerate(current_spots_data):
            if i not in matched_new:
                spot = ParkingSpot(ns["cx"], ns["cy"], ns["w"], ns["h"], taken=True)
                spot.last_seen = now
                spot.history.append(True)
                updated.append(spot)

        self.spots = updated

    def _evaluate_status(self, spot):
        if len(spot.history) < 5:
            return

        ratio = sum(spot.history) / len(spot.history)
        now = time.time()

        if ratio > 0.5:
            if spot.pending:
                spot.pending = False
            if not spot.taken:
                spot.taken = True
                self.last_events.append({"spot_id": spot.id, "event": "taken"})

        elif ratio < 0.3:
            if spot.taken:
                if not spot.pending:
                    spot.pending = True
                    spot.pending_start = now
                elif now - spot.pending_start > 4.0:
                    spot.taken = False
                    spot.pending = False
                    self.last_events.append({"spot_id": spot.id, "event": "opened"})

    def calibrate(self, frame):
        self.spots.clear()
        self.last_events.clear()
        ParkingSpot.next_id = 1

        self.detect_cars(frame)
        if len(self.cars) == 0:
            return {"ok": False, "message": "No vehicles found. Point the phone at parked cars first."}

        current = self._compute_current_spots(frame)
        now = time.time()
        for sd in current:
            spot = ParkingSpot(sd["cx"], sd["cy"], sd["w"], sd["h"], taken=True)
            spot.last_seen = now
            spot.history.append(True)
            self.spots.append(spot)

        self.calibrated = True
        return {
            "ok": True,
            "message": f"Tracking {len(self.spots)} vehicles.",
        }

    def process_frame(self, frame):
        self.frame_count += 1
        self.last_events = []

        self.detect_cars(frame)

        if self.calibrated:
            current = self._compute_current_spots(frame)
            self._match_and_update_spots(current)

        return self.get_state()

    def reset(self):
        self.spots.clear()
        self.cars.clear()
        self.calibrated = False
        self.frame_count = 0
        self.last_events.clear()
        ParkingSpot.next_id = 1

    @property
    def taken_spots(self):
        return [s for s in self.spots if s.taken]

    @property
    def open_spots(self):
        return [s for s in self.spots if not s.taken and not s.pending]

    @property
    def pending_spots(self):
        return [s for s in self.spots if s.pending]

    def get_state(self):
        return {
            "calibrated": self.calibrated,
            "taken": len(self.taken_spots),
            "open": len(self.open_spots),
            "pending": len(self.pending_spots),
            "total": len(self.spots),
            "cars_detected": len(self.cars),
            "spots": [
                {
                    "id": s.id,
                    "status": "pending" if s.pending else ("taken" if s.taken else "open"),
                    "cx": s.cx,
                    "cy": s.cy,
                    "w": s.w,
                    "h": s.h,
                }
                for s in self.spots
            ],
            "events": self.last_events,
        }
