"""
Maps Sabre Bargain Finder Max (v5 grouped response) into application-owned flight offers.

BFM returns descriptor tables (legDescs, scheduleDescs, baggageAllowanceDescs) that itineraries reference by id.
Times are kept as local airport times with their UTC offset (e.g. 2026-12-14T09:15:00-05:00); nothing is converted to
the server's time zone. Prices are Decimal and always carry the currency Sabre returned. Missing data stays None.
"""
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional

CABIN_NAMES = {"Y": "economy", "S": "premium_economy", "C": "business", "F": "first"}


def _money(value: Any) -> Optional[str]:
    if value is None:
        return None
    return str(Decimal(str(value)).quantize(Decimal("0.01")))


def _local_iso(day: date, time_with_offset: Optional[str], day_adjustment: int = 0) -> Optional[str]:
    """`09:15:00-05:00` on `day` (+ adjustment days) -> `2026-12-14T09:15:00-05:00`."""
    if not time_with_offset:
        return None
    return f"{(day + timedelta(days=day_adjustment)).isoformat()}T{time_with_offset}"


def _minutes_between(a_iso: Optional[str], b_iso: Optional[str]) -> Optional[int]:
    if not a_iso or not b_iso:
        return None
    try:
        delta = datetime.fromisoformat(b_iso) - datetime.fromisoformat(a_iso)
    except ValueError:
        return None
    return int(delta.total_seconds() // 60)


def _baggage(info: List[Dict[str, Any]], allowances: Dict[int, Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for entry in info or []:
        allowance = allowances.get((entry.get("allowance") or {}).get("ref"), {})
        for seg in entry.get("segments") or []:
            out.append({
                "segment_index": seg.get("id"),
                "pieces": allowance.get("pieceCount"),
                "weight": allowance.get("weight"),
                "unit": allowance.get("unit"),
                "description": (allowance.get("description1") or allowance.get("description2")),
                "provision": entry.get("provisionType"),
            })
    return out


def map_bfm_response(raw: Dict[str, Any], cabin: Optional[str] = None) -> List[Dict[str, Any]]:
    root = raw.get("groupedItineraryResponse") or {}
    legs_by_id = {l["id"]: l for l in root.get("legDescs", [])}
    schedules_by_id = {s["id"]: s for s in root.get("scheduleDescs", [])}
    allowances = {a["id"]: a for a in root.get("baggageAllowanceDescs", [])}
    offers: List[Dict[str, Any]] = []

    for group in root.get("itineraryGroups", []):
        leg_dates = [date.fromisoformat(d["departureDate"]) for d in group["groupDescription"]["legDescriptions"]]
        for itin in group.get("itineraries", []):
            pricing = (itin.get("pricingInformation") or [None])[0]
            fare = (pricing or {}).get("fare") or {}
            total = fare.get("totalFare") or {}
            if not pricing or total.get("totalPrice") is None or not total.get("currency"):
                continue  # never show an itinerary without a real price and currency

            legs: List[Dict[str, Any]] = []
            flat_segment_index = 0
            for leg_no, leg_ref in enumerate(itin.get("legs", [])):
                leg_desc = legs_by_id.get(leg_ref.get("ref"))
                if not leg_desc:
                    break
                day = leg_dates[leg_no] if leg_no < len(leg_dates) else leg_dates[-1]
                segments: List[Dict[str, Any]] = []
                for sched_ref in leg_desc.get("schedules", []):
                    sched = schedules_by_id.get(sched_ref.get("ref"))
                    if not sched:
                        continue
                    dep, arr, carrier = sched.get("departure", {}), sched.get("arrival", {}), sched.get("carrier", {})
                    dep_day_adj = sched_ref.get("departureDateAdjustment", 0)
                    seg_day = day + timedelta(days=dep_day_adj)
                    dep_iso = _local_iso(day, dep.get("time"), dep_day_adj)
                    arr_iso = _local_iso(seg_day, arr.get("time"), arr.get("dateAdjustment", 0))
                    segments.append({
                        "segment_index": flat_segment_index,
                        "marketing_carrier": carrier.get("marketing"),
                        "operating_carrier": carrier.get("operating"),
                        "flight_number": f"{carrier.get('marketing', '')} {carrier.get('marketingFlightNumber', '')}".strip(),
                        "origin": dep.get("airport"),
                        "destination": arr.get("airport"),
                        "origin_terminal": dep.get("terminal"),
                        "destination_terminal": arr.get("terminal"),
                        "departure_local": dep_iso,
                        "arrival_local": arr_iso,
                        "duration_minutes": sched.get("elapsedTime"),
                        "aircraft": (carrier.get("equipment") or {}).get("code"),
                        "layover_minutes_after": None,
                    })
                    flat_segment_index += 1
                for a, b in zip(segments, segments[1:]):
                    a["layover_minutes_after"] = _minutes_between(a["arrival_local"], b["departure_local"])
                if not segments:
                    continue
                legs.append({
                    "direction": "outbound" if leg_no == 0 else ("return" if leg_no == 1 else f"leg_{leg_no + 1}"),
                    "origin": segments[0]["origin"],
                    "destination": segments[-1]["destination"],
                    "departure_local": segments[0]["departure_local"],
                    "arrival_local": segments[-1]["arrival_local"],
                    "duration_minutes": leg_desc.get("elapsedTime"),
                    "stops": len(segments) - 1,
                    "segments": segments,
                })
            if not legs:
                continue

            pax = (fare.get("passengerInfoList") or [{}])[0].get("passengerInfo", {})
            # Booking class (RBD) per flight, in itinerary order: needed to book the same inventory later.
            codes = [seg.get("segment", {}).get("bookingCode")
                     for comp in pax.get("fareComponents", []) for seg in comp.get("segments", [])]
            for idx, seg in enumerate(seg for leg in legs for seg in leg["segments"]):
                seg["booking_class"] = codes[idx] if idx < len(codes) else None
            first_seg = pax.get("fareComponents", [{}])[0].get("segments", [{}])[0].get("segment", {})
            offers.append({
                "sabre_itinerary_id": itin.get("id"),
                "validating_carrier": fare.get("validatingCarrierCode"),
                "carriers": sorted({s["marketing_carrier"] for l in legs for s in l["segments"] if s["marketing_carrier"]}),
                "total_amount": _money(total["totalPrice"]),
                "currency": total["currency"],
                "taxes_amount": _money(total.get("totalTaxAmount")),
                "base_amount": _money(total.get("equivalentAmount") or total.get("baseFareAmount")),
                "base_currency": total.get("equivalentCurrency") or total.get("baseFareCurrency"),
                "refundable": (not pax["nonRefundable"]) if "nonRefundable" in pax else None,
                "cabin": CABIN_NAMES.get(first_seg.get("cabinCode"), cabin),
                "seats_available": first_seg.get("seatsAvailable"),
                "last_ticket_date": fare.get("lastTicketDate"),
                "last_ticket_time": fare.get("lastTicketTime"),
                "baggage": _baggage(pax.get("baggageInformation", []), allowances),
                "legs": legs,
                "total_duration_minutes": sum(l["duration_minutes"] or 0 for l in legs) or None,
                "max_stops": max(l["stops"] for l in legs),
            })
    return offers
