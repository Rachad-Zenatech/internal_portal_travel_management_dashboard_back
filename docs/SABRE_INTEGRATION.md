# Sabre sandbox integration

Sandbox (CERT) only. Flight search and flight bookings (held PNRs via the Booking Management API). Payment,
ticketing, voids and refunds are not implemented.

## Setup

Backend `.env` (names only; values are never logged or sent to the frontend):

| Variable | Purpose |
|---|---|
| `SABRE_SANDBOX_ID` | Sabre sandbox user id (v2 token credential) |
| `SABRE_SANDBOX_PASSWORD` | Sabre sandbox password |
| `SABRE_API_BASE_URL` | Optional. Default `https://api.cert.platform.sabre.com`. Non-CERT hosts are refused. |
| `SABRE_PSEUDO_CITY_CODE` | Optional. Default `F9CE` (the PCC that worked with these sandbox credentials). |
| `SABRE_SEARCH_TTL_MINUTES`, `SABRE_MAX_RESULTS`, `SABRE_TIMEOUT_SECONDS`, `SABRE_MAX_RETRIES` | Optional tuning |

Tables (`sabre_search_sessions`, `sabre_bookings`, `sabre_probe_runs`; `sabre_trip_drafts` is the legacy drafts table, no longer used) are created on server start by
`postgresql_db/schemas/setup_sabre_schema.py`; there is no Alembic migration.

Permissions: ordinary users search and manage their own drafts. The `SABRE_ADMIN` PBAC module controls diagnostics:
`READ` = view diagnostics, `UPDATE` = run the live check.

## Capability findings (CERT, probed 2026-10-30 against the 57-API developer-portal catalog)

The full per-API list lives in the app (Sabre → Search & Book → Diagnostics, `SABRE_ADMIN` READ) and is refreshed with
"Run check" (`SABRE_ADMIN` UPDATE); results are stored in `sabre_probe_runs`. Catalog data: `services/sabre/sabre_catalog.py`.

Authentication: `POST /v2/auth/token` (v3 returns `invalid_client` for these credentials), token valid 604800 s.

| Result | APIs (version) |
|---|---|
| Working, used by the app | Bargain Finder Max v5 (`POST /v5/offers/shop`), Airline Lookup v1, Airports at Cities v1, OAuth token v2 |
| Working, not used | Aircraft Equipment, Airline Alliance, City Pairs, Countries, POS Countries, Multi-Airport City, Response View, Theme Lookup, Theme Airports, Top Destinations, Travel Seasonality, Custom Region (deprecated) |
| Reachable (access exists, request schema not verified) | Flight Check v1 (`/v1/offers/flightcheck`, needs `offerItemIds`), Flight Search v1, Revalidate Itinerary v5, Geo Search/Code v4, Hotel Avail v4.1, Hotel List v4.1, Hotel Content/Descriptive/Details/Lead Rate/Rate Info/Price Check |
| Accepted, no data on CERT | Flight Shop v1 and Flight Shop Lite v1 (valid request, no offers), Geo Autocomplete v2, Low Fare History/Forecast, Destination Finder, Flights To, InstaFlights |
| Denied | Custom Theme (401); Create PNR v2.4.0 and Issue ticket v1.2.1 (403 "no access privileges", not in the catalog) |
| Path unknown (404) | Rail, Flight Refresh, Carbon Emissions, Hotel Chain/Image/Media, Rbd for Cabin, Manage Ancillary, Advanced Calendar, Lead Price Calendar, Seasonality Airports |
| Not probed on purpose | Ad Event Tracking, FraudCheck, Orchestration Payments, Lodging Preferencing, Custom Response View, Alternate Date/Airport (BFM extensions) |

**Flight booking is not available.** Create PNR (v2.4.0) and legacy ticketing return 403 "no access privileges". The
Booking Management API (v1.34, `/v1/trip/orders`: createBooking, getBooking, modifyBooking, cancelBooking,
checkFlightTickets, fulfillFlightTickets, voidFlightTickets, refundFlightTickets) accepts and validates requests, but
Sabre answers `UNAUTHORIZED_ACCESS` once they reach the booking systems: `getBooking` for a booking that cannot exist, and
`createBooking` with a deliberately unbookable segment (carrier ZZ, so it can never create a PNR) fails with "The service
PassengerDetailsRQ returned an authorization failure". The routes are therefore reported as reachable but the capability
as denied, and nothing was built on top of them. To proceed, your Sabre account manager must enable booking for this
account; check the Diagnostics page afterwards (the "authorization check" row will change from Denied).

Bargain Finder Max is flagged `premium` in Sabre's catalog. It works in CERT, but reachability is not proof of free
commercial terms; confirm under your Sabre agreement before production use.

## Versions (portal listing vs sandbox-collection document)

Diagnostics checks 81 entries: the 57 APIs in the portal's try-it-out list plus 24 more named in a sandbox-collection
document (a third-party summary, partly marked unverified). For each API it shows the portal version, the documented
latest version when it differs, and probes candidate newer versions on CERT. Last full check: 2026-10-30.

| API | Portal | Documented | CERT result for the newer version |
|---|---|---|---|
| Get Hotel Avail | v4.1 | v5.0 | `/v5/get/hotelavail` reachable; every request body tried is rejected (schema not verified) |
| Get Hotel Details | v3 | v5.1 | `/v5/get/hoteldetails` reachable |
| Hotel Lead Rate / Rate Info | v4 | v5 | `/v5/get/hotelleadrate`, `/v5/get/hotelrateinfo` reachable |
| Hotel Price Check | v4 | v5 | `/v5/hotel/pricecheck` reachable |
| Get Hotel Media | v1 | 2.0.0 | `/v2.0.0/get/hotelmedia` denied (403) |
| OAuth Token | v2 | v3 | `/v3/auth/token` answers 400: v3 expects a client id/secret pair, these credentials are the v2 form |
| Flights To, InstaFlights | v1 | n/a | `/v2/...` routes answer (no sample data) |
| Advanced Calendar, Destination Finder, Lead Price Calendar, Low Fare Forecast, Custom Region/Theme | deprecated | n/a | no newer route answered at the next version numbers |

Collection-only APIs: Get Vehicle Availability v2 and Leg Detection answer; Booking Management API (getBooking,
cancelBooking, modifyBooking, createBooking) answers and validates; Exchange Booking, Hotel Search v2, Get Polygon Info
and Get Seats Agency (401 "Pcc is not present") are refused; the remaining ones had no path that answered, and the MCP
products are not probed. Hotels, cars and Flight Check stay disabled because no request body could be verified.
Booking Management's createBooking was probed with an empty body only; no booking was created.

## Behaviour notes

* Prices are Decimal strings with the currency Sabre returned; itineraries without both are dropped.
* Times are local airport wall-clock times with their UTC offset; arrival date adjustments are applied; layovers are
  computed from offsets.
* The UI filters results instantly in the browser (stops, price, airlines, departure and return time buckets, total
  travel time, refundable, checked bag) and sorts by cheapest / fastest / earliest. The API still accepts server-side
  filters, but the UI no longer sends them.
* Search results expire after `SABRE_SEARCH_TTL_MINUTES`. Prices are not re-validated (Flight Check unavailable).
* Booking (Book button, Bookings page): `POST /api/travel/sabre/bookings` maps the stored offer (flights with their booking
  class, travelers by type, lead contact) onto `createBooking` (v1.34) and keeps a price guard (`INCREASE_BY_PERCENT`,
  `SABRE_PRICE_TOLERANCE_PERCENT`, default 2). It only creates a held reservation: no payment, no ticketing. `getBooking` refreshes
  it and `cancelBooking` (`cancelAll`) releases it; ticketed bookings are not cancelled here.
* A `sabre_bookings` row is written before the Sabre call with a unique index per user, search and offer, so a double submit
  cannot create two bookings. A refusal or rejected request is stored as `failed` (retry allowed); a timeout or Sabre 5xx is
  stored as `unknown` and blocks retries until checked with Sabre.
* The price the user saw must equal the stored offer (`accepted_total`), and the search must be younger than
  `SABRE_SEARCH_TTL_MINUTES`; otherwise the booking is refused before anything is written.
* **Current account status:** Sabre answers `UNAUTHORIZED_ACCESS` for booking on this sandbox account, so every attempt is recorded as
  failed with that reason. The success path (confirmation id, refresh, cancel) is covered by mocked tests only; it has not run
  against real CERT. Re-check Diagnostics ("authorization check") after your account manager enables booking.

## Tests

Mocked: `python -m unittest tests.test_sabre_integration -v` (token caching, single-flight refresh, 401 re-auth,
error classification, mapping, filters, models, booking request mapping and the create-booking flow). CERT checks are manual: Diagnostics page → "Run check".
