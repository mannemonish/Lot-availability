# Sightline - Lot Availability System

## Quick Start

```bash
cd sightline
pip install -r requirements.txt
python server.py
```

Then open `https://YOUR-MAC-IP:8443` on your iPhone.

---

## What's New: Lot Availability

Your friend handles **OCR** (license plate detection). You handle **Lot Availability**.

### New Files

| File | Purpose |
|------|---------|
| `db.py` | Extended database with lots, spots, sessions, reservations |
| `lot_manager.py` | Bridges AI vision → database (the key file) |
| `server.py` | Updated server with all lot APIs |
| `static/lots.html` | Lots availability page with filters |

### How It Works

```
┌─────────────┐     ┌─────────────┐     ┌─────────────┐
│   iPhone    │────▶│  vision.py  │────▶│ lot_manager │────▶ Database
│   Camera    │     │  (ParkingAI)│     │  .py        │
└─────────────┘     └─────────────┘     └─────────────┘
                          │                    │
                          ▼                    ▼
                    Detects cars        Tracks availability
                    Finds spots         Per-lot stats
                    Open/Taken          History & analytics
```

---

## API Endpoints

### Lot Availability

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/lots` | GET | Get all parking lots |
| `/api/lots/{id}` | GET | Get lot details + spots |
| `/api/lots/{id}/availability` | GET | Real-time availability |
| `/api/availability` | GET | All lots availability |
| `/api/lots/active` | POST | Set which lot camera monitors |
| `/api/lots/permit/{type}` | GET | Lots for permit type |
| `/api/check-permit` | POST | Check if permit valid for lot |
| `/api/find-spot` | GET | Find an open spot |

### Reservations

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/reserve` | POST | Reserve a spot |
| `/api/reservation` | GET | Get user's reservation |
| `/api/reservation/cancel` | POST | Cancel reservation |

### Paid Parking

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/parking/enter` | POST | Enter paid lot (start timer) |
| `/api/parking/exit` | POST | Exit lot (calculate cost) |
| `/api/parking/pay` | POST | Pay for session |
| `/api/parking/session` | GET | Get active session |

---

## How to Use

### 1. Select a Lot

Go to `/lots` page → Select which lot the camera is monitoring:

```javascript
// API call
POST /api/lots/active
{ "lot_id": 1 }
```

### 2. Point Camera & Calibrate

The vision.py detects cars and creates spots. The lot_manager automatically syncs to database.

### 3. Real-time Updates

All connected clients get WebSocket updates with lot availability:

```javascript
// WebSocket message includes:
{
  "calibrated": true,
  "spots": [...],
  "lot": {
    "lot_id": 1,
    "name": "Commuter Lot A",
    "open": 12,
    "taken": 38,
    "total": 50,
    "occupancy_percent": 76.0
  }
}
```

---

## Permit Access Rules

| Permit Type | Can Park In |
|-------------|-------------|
| Commuter | commuter, visitor, paid |
| Resident | resident, commuter, visitor, paid |
| Faculty | faculty, commuter, visitor, paid |
| Visitor | visitor, paid |

---

## Default Lots

Database comes pre-loaded with:

1. **Commuter Lot A** (50 spots) - commuter
2. **Commuter Lot B** (75 spots) - commuter
3. **Resident Lot** (100 spots) - resident
4. **Faculty Lot** (30 spots) - faculty
5. **Visitor Parking** (20 spots) - visitor
6. **Parking Deck** (200 spots) - paid

---

## Merging with OCR (Your Friend's Part)

When he's ready, the merge point is in `server.py`:

```python
# In api_frame():
state = ai.process_frame(frame)

# Add OCR detection here:
detected_plate = ocr_detect_plate(frame)  # His function

if detected_plate:
    # Check if plate matches a user
    # Check permit validity
    # Start/end parking sessions automatically
    pass
```

---

## Pages

| URL | Description |
|-----|-------------|
| `/` | Camera page (phone.html) |
| `/lots` | Lot availability with filters |
| `/app` | Permit check |
| `/login` | Login |
| `/signup` | Sign up |
| `/profile` | Vehicle profile |

---

## Database Tables

### New Tables

- **lots** - Parking lot info (name, type, capacity, rates)
- **spots** - Individual spots with coordinates
- **spot_status** - Real-time status (open/taken/pending/reserved)
- **parking_sessions** - Entry/exit tracking for paid parking
- **availability_history** - Historical data for analytics
- **reservations** - User spot reservations

---

## Example Usage

### Check availability for a lot:

```bash
curl https://localhost:8443/api/lots/1/availability
```

Response:
```json
{
  "ok": true,
  "availability": {
    "lot_id": 1,
    "name": "Commuter Lot A",
    "lot_type": "commuter",
    "total": 50,
    "open": 12,
    "taken": 38,
    "occupancy_percent": 76.0
  }
}
```

### Find an open spot:

```bash
curl https://localhost:8443/api/find-spot?lot_id=1
```

Response:
```json
{
  "ok": true,
  "spot": {
    "id": 7,
    "spot_number": "P7",
    "status": "open",
    "cx": 245,
    "cy": 180
  }
}
```

### Reserve a spot (requires login):

```bash
curl -X POST https://localhost:8443/api/reserve \
  -H "Content-Type: application/json" \
  -d '{"lot_id": 1, "spot_number": "P7"}'
```

---

## Next Steps

1. ✅ Lot availability tracking (DONE - your part)
2. ⬜ OCR integration (your friend's part)
3. ⬜ Navigation to spot
4. ⬜ Push notifications
5. ⬜ Payment integration (Stripe)
6. ⬜ Apple Maps / Google Maps integration

---

Good luck! 🚀
