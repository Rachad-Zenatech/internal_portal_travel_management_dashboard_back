# Navan Travel & Expense Integration Guide

This guide details the architecture, configuration, endpoints, data models, error diagnostics, and support checklists for the Navan API integration in the ZenaTech Travel Management portal.

---

## 1. Architecture Overview

The Navan integration connects our backend directly to Navan's corporate travel and expense platform via OAuth 2.0 Client Credentials:

```text
+-------------------------------------------------------------+
|                      FastAPI Backend                        |
|                                                             |
|  +-------------------------------------------------------+  |
|  |                 NavanClient (Reusable)                |  |
|  |  * In-Memory Token Manager (expires_in - 300s cache)   |  |
|  |  * Automatic 401 Single-Refresh Retry                 |  |
|  |  * 429 Rate Limit Handling (Retry-After / Backoff)     |  |
|  |  * 500 Diagnostic Reporting (X-Request-Id, Timestamp) |  |
|  |  * Strict int64 Unix Epoch Seconds Date Conversion    |  |
|  +-------------------------------------------------------+  |
|           |                                 |               |
|           v                                 v               |
|  +-------------------+             +---------------------+  |
|  |  fetch_bookings() |             |   fetch_expenses()  |  |
|  |  (/v1/bookings)   |             | (/v1/liquid/reports)|  |
|  +-------------------+             +---------------------+  |
|           |                                 |               |
|           +----------------+----------------+               |
|                            |                                |
|                            v                                |
|            +-------------------------------+                |
|            | Normalization & Event Accordion|               |
|            | (Zero synthetic/invented data)|                |
|            +-------------------------------+                |
+-------------------------------------------------------------+
                            |
           HTTPS Bearer Token Authentication
                            |
                            v
               +-------------------------+
               |     Navan API Cloud     |
               |  (api.navan.com / auth) |
               +-------------------------+
```

---

## 2. Authentication Specification

- **Method**: OAuth 2.0 `client_credentials`
- **Token Endpoint**: `POST https://api.navan.com/ta-auth/oauth/token`
- **Request Headers**:
  ```http
  Content-Type: application/x-www-form-urlencoded
  Accept: application/json
  ```
- **Request Body**:
  ```text
  grant_type=client_credentials&client_id=<NAVAN_CLIENT_ID>&client_secret=<NAVAN_CLIENT_SECRET>
  ```
- **Token Caching Strategy**:
  - The token endpoint returns `access_token` and `expires_in` (typically 43,200 seconds / 12 hours).
  - The `NavanClient` caches the token in memory with an expiration buffer of `300 seconds` (`expires_in - 300s`).
  - Thread-safe concurrency is handled with `asyncio.Lock()`.
  - **401 Unauthorized Recovery**: If a request receives a 401, the client automatically invalidates its cached token and re-authenticates **exactly once** before retrying the failed request, preventing infinite retry loops.

---

## 3. Date Filtering & Units: The int64 Requirement

> [!IMPORTANT]
> **Why Navan returns HTTP 500 on date filters:**
> The Navan API gateway requires date parameters (`startDateFrom`, `startDateTo`, `createdFrom`, `createdTo`, `updatedFrom`, `updatedTo`) to be **integer `int64` Unix epoch seconds (UTC)**.
> - Passing date strings (e.g., `startDateFrom=2026-01-01`) causes the backend Spring framework at Navan to crash with an unhandled `HTTP 500 Internal Server Error`.
> - Passing millisecond timestamps (13 digits > 1e11) causes filters to target the year 58000+, returning zero items.
>
> The integration includes `to_unix_epoch_seconds()` which converts calendar dates, ISO strings, and `datetime` objects into clean int64 seconds.

### Default Lookback Range
For the initial baseline synchronization (January 1, 2026 through October 22, 2026 UTC):
- `startDateFrom` / `createdFrom`: `1767225600` (2026-01-01 00:00:00 UTC)
- `startDateTo` / `createdTo`: `1792713599` (2026-10-22 23:59:59 UTC)

---

## 4. Booking Retrieval (`GET /v1/bookings`)

### Pagination
- Supported parameters: `page` (0-indexed) and `size` (default 10 or 50).
- Navan responses provide pagination metadata in `page`:
  ```json
  "page": {
    "totalElements": 251,
    "currentPage": 0,
    "pageSize": 10,
    "totalPages": 26
  }
  ```
- In addition, cursor-based pagination is supported via `nextCursor` when returned by the gateway.
- The `fetch_bookings()` method automatically retrieves all pages sequentially without premature stopping or duplicating records.

### Embedded Transactions
- Querying with `includeTransactions=true` instructs Navan to attach the full array of transaction cards, charges, and taxes directly to each booking (`booking.transactions`), ensuring booking-level expense auditability even when standalone Liquid reports are unavailable.

---

## 5. Expense Retrieval (`GET /v1/liquid/reports`) & Diagnostics

- **Target Route**: Configurable via `NAVAN_EXPENSE_ENDPOINT` (default `/v1/liquid/reports` with `reportType=TRANSACTIONS`).
- **Independent Flow**: Expense fetching is decoupled from travel bookings with separate pagination and date boundaries.
- **Handling HTTP 403 Forbidden**:
  When querying Liquid endpoints with tokens containing `liquid:read`, Navan may return:
  ```json
  {
    "timestamp": "2026-10-23T03:00:02.147+00:00",
    "status": 403,
    "error": "Forbidden",
    "message": "Access forbidden. Please contact Navan support for further assistance."
  }
  ```
  The integration captures this status distinctly, returning safe diagnostics and explaining that Navan Liquid Expense management must be provisioned on the company account side.

---

## 6. Record Normalization & Linking

### Zero Synthetic Inventions
- Fields are mapped strictly when present in API responses:
  - `booking_id`: from `bookingId`, `id`, or `uuid`
  - `booking_type`: `FLIGHT`, `HOTEL`, `CAR`, or `RAIL`
  - `traveler_name`, `traveler_email`, `employee_id`
  - `confirmation_number`, `start_date`, `end_date`, `amount`, `currency`
  - `raw_data`: entire unaltered API payload is preserved for forensic inspection
- **Vehicle Rentals**: Car rentals with missing vehicle names default strictly to `"No Vehicles information"`. Unpaid car bookings with confirmation numbers show `"Payment Not Made - No Car Information yet"`.

### Identifier Linking
- `link_bookings_and_expenses(bookings, expenses)` matches expenses to bookings strictly by verified `booking_id`.
- Unlinked expenses are placed into `unlinked_expenses` rather than guessing.

---

## 7. Group Events Reconstruction (Accordion View)

`get_group_events()` organizes bookings into an accordion dictionary keyed by Event Name:
- Priority extraction: `eventName` -> `groupEventName` -> `event.name` -> custom fields (`tripPurpose`, `Event`) -> `tripName`.
- Aggregates:
  - `total_bookings`
  - `total_spend` (itemized per currency)
  - `attendees` (deduplicated by `employee_id` / email / name, flagged `EMPLOYEE` vs `GUEST`)
  - `bookings` (itemized flight, hotel, car, rail summaries)

---

## 8. Setup Instructions

1. Copy `.env.example` to `.env`:
   ```bash
   cp .env.example .env
   ```
2. Fill in your Navan credentials in `.env`:
   ```bash
   NAVAN_CLIENT_ID=your_navan_client_id
   NAVAN_CLIENT_SECRET=your_navan_client_secret
   NAVAN_BASE_URL=https://api.navan.com
   NAVAN_TOKEN_URL=https://api.navan.com/ta-auth/oauth/token
   ```
3. Run automated tests (offline mock suite):
   ```bash
   python -m unittest tests/test_navan_integration.py
   ```
4. Start the backend:
   ```bash
   uvicorn server:app --host 0.0.0.0 --port 8008 --reload
   ```

---

## 9. API Endpoints Reference

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/navan/status` | Connection health, token validation, allowed IP check |
| `GET` | `/api/navan/bookings/live` | Live query to Navan `/v1/bookings` with date ranges & pagination |
| `GET` | `/api/navan/expenses/live` | Live query to Navan Liquid Expense API |
| `GET` | `/api/navan/group-events` | Reconstructed group events accordion from bookings |
| `GET` | `/api/travel/all-trips` | Grouped Trips/Events view for the UI accordion |
| `POST`| `/api/navan/sync` | Full database synchronization of bookings & expenses |

---

## 10. Navan Support Confirmation Checklist

If encountering unexpected behavior with Navan API:

1. **HTTP 500 on `/v1/bookings`**:
   - Verify date parameter units: must be integer `int64` Unix epoch seconds (e.g. `1767225600`), **not** strings like `"2026-01-01"`.
   - Confirm with Navan Support if your company requires `createdFrom`/`createdTo` vs `startDateFrom`/`startDateTo`.
2. **HTTP 403 on `/v1/liquid/reports`**:
   - The token contains `liquid:read`, but the tenant does not have Navan Liquid provisioned.
   - Request Navan Support or your Customer Success Manager to activate the Liquid API module for your client ID.
3. **Allowed IPs Restriction**:
   - If `status: "ip_restricted"`, your egress IP is not in Navan's allowed list. Add your server's public IP in Navan Admin > Settings > Integrations.
