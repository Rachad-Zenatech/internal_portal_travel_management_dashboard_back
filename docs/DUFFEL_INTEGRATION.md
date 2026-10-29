# Duffel Travel Booking Integration (flights, hotels, rental cars)

Backend-only integration with the [Duffel API](https://duffel.com/docs). Sandbox (test mode) by default. The browser
never sees the Duffel token or Duffel response shapes.

## Configuration (`.env`, see `.env.example`)

| Variable | Default | Notes |
|---|---|---|
| `DUFFEL_ACCESS_TOKEN` | – | `duffel_test_…`. In test mode `DUFFEL_SANDBOX_TOKEN` is accepted as a fallback. |
| `DUFFEL_ENVIRONMENT` | `test` | `test` requires a `duffel_test_` token. `live` is refused unless `DUFFEL_ALLOW_LIVE_BOOKINGS=true` **and** a `duffel_live_` token is set. |
| `DUFFEL_API_BASE_URL` | `https://api.duffel.com` | |
| `DUFFEL_API_VERSION` | `v2` | Sent as `Duffel-Version` (confirmed in the test-mode docs and against the sandbox). |
| `DUFFEL_WEBHOOK_SECRET` | – | Secret of the webhook created in the Duffel dashboard. Without it the webhook endpoint answers 503. |
| `DUFFEL_PAYMENT_TYPE` | `balance` | Sandbox payment type for flight orders. |
| `DUFFEL_GEOCODER_URL` | – | Optional Nominatim-compatible geocoder for hotel/car destinations (Duffel has no geocoding endpoint). Without it, lookups use the existing airport service coordinates + manual lat/long entry. |

## Account setup

1. Duffel dashboard → *More → Developers → Access tokens* → create a **test** token → `.env`.
2. **Stays** and **Cars** need separate access approval from Duffel (<https://duffel.com/contact-us>). Until enabled, the UI
   shows a "Duffel access required" state for that product only; the others keep working. Nothing is mocked.
3. Webhooks: dashboard → *Developers → Webhooks* → URL `https://<host>/api/travel/duffel/webhooks` (HTTPS, public) → copy the
   secret to `DUFFEL_WEBHOOK_SECRET`. Subscribe to order, stays-booking and cars-booking events. One webhook URL per mode.
4. Permissions: ordinary users see/cancel only their own (or ones they booked) reservations. The PBAC module
   `DUFFEL_ADMIN` grants delegated/admin access: `READ` = view all, `CREATE` = book on behalf of another user,
   `UPDATE` = cancel/refresh/pay others' bookings and run reconciliation. Super admins have all of these.

## API (all under `/api/travel/duffel`, authenticated unless noted)

`GET /status`, `GET /sandbox-preset`, `GET /places?q=` (Duffel Places), `GET /locations?q=`,
`POST /flights/search`, `POST /stays/search`, `POST /stays/rates`, `POST /cars/search`, `GET /searches/{id}`,
`POST /checkout`, `POST /book`, `GET /bookings`, `GET /bookings/{id}`, `POST /bookings/{id}/refresh`,
`POST /bookings/{id}/pay` (held flight orders), `POST /bookings/{id}/cancellation-quote`, `POST /bookings/{id}/cancel`,
`GET|POST /trips`, `POST /admin/reconcile`, `POST /webhooks` (signature-verified, unauthenticated).

## Workflows (as implemented; verified against the sandbox where marked)

* **Flights** (verified): offer request → `GET /air/offers/{id}` re-validation → `POST /air/orders` (`instant` with `balance`
  payment, or `hold` when the offer allows it, then `POST /air/payments`) → cancel via `POST /air/order_cancellations`
  (quote shows refund) → `…/actions/confirm`.
* **Cars** (search, quote, postpaid booking, cancel verified): `POST /cars/search` → `POST /cars/quotes` → `POST /cars/bookings`
  → `POST /cars/bookings/{id}/actions/cancel`. **Prepaid and guarantee rates require a card (`card_id` or 3-D Secure
  session)** — not supported in this release (no card data may touch this app), so those rates are shown but not selectable.
* **Stays** (implemented from the documentation; *not verified – the sandbox account has no Stays access*): `POST /stays/search`
  → `…/search_results/{id}/actions/fetch_all_rates` → `POST /stays/quotes` → `POST /stays/bookings` →
  `POST /stays/bookings/{id}/actions/cancel`.

Price protection: the user's displayed total is only compared with the supplier's *current* total. On mismatch the API returns
`price_changed` with the new quote and nothing is purchased until the user accepts it. Offers/quotes past `expires_at` are rejected.

## Duplicate / unknown-outcome handling

* `duffel_booking_attempts` has a unique `(user_id, idempotency_key)` and a partial unique index allowing only one
  in-progress/unknown/successful create attempt per checkout. Duffel's `Idempotency-Key` header is sent but **not relied on**
  (a repeated key with the same offer was rejected by Duffel, not replayed).
* Timeouts, 5xx, and Duffel's message-only 200/202 answers ("pending confirmation, webhook will follow") mark the attempt
  `unknown`; the user is told not to rebook, and re-purchase is blocked until the attempt resolves.
* The supplier id is written to the attempt before the booking row, so a DB failure after purchase is completed by reconciliation.
* Reconciliation (`DUFFEL_RECONCILE_INTERVAL_SECONDS`, default 300 s): looks flights/stays up by `metadata.attempt_id`; cars have no
  documented list endpoint, so they resolve by webhook and move to `needs_review` after 24 h. It also refreshes stale
  bookings, retries failed webhook events and purges expired searches/raw payloads (`DUFFEL_PAYLOAD_RETENTION_DAYS`).

## Webhooks

`X-Duffel-Signature: t=<ts>,v1=<hex>` = HMAC-SHA256 over `"<ts>.<raw body>"` with the webhook secret; compared in constant time.
Events are persisted (unique `event_id`) before processing; duplicates are no-ops; state is always re-read from Duffel, so
out-of-order delivery is harmless; notifications are sent only after the update is saved. Processing failures return 500 so
Duffel retries. No timestamp tolerance is enforced (Duffel documents none; retries last 72 h).

## Data model (`postgresql_db/schemas/setup_duffel_schema.py`, applied at startup like the other `setup_*` modules)

`duffel_trips`, `duffel_trip_travelers`, `duffel_search_sessions`, `duffel_checkouts`, `duffel_bookings`,
`duffel_booking_attempts`, `duffel_booking_status_history`, `duffel_cancellations`, `duffel_webhook_events`.
Money is `NUMERIC(14,2)`; booking/payment/fulfilment statuses are separate columns; no card data is stored; traveler data is
limited to name/email; raw supplier payloads are purged after the retention window.

## Sandbox / supplier limits (verified against the API)

* **Cars:** the sandbox has no real rental inventory. Real cities/airports always return 0 rates; test cars appear only at the
  exact Duffel Test Drive coordinates (-24.38, -128.32) – even 5 km away returns nothing. The UI explains this and offers a
  one-click "Search the sandbox Test Drive". Test Drive results do not depend on dates, driver age or country.
* **Car search radius must be <= 10 km** (Duffel returns 422 otherwise; not stated in the docs). Enforced in the API model and the form.
* Prepaid / guarantee car rates need a card (`card_id` or 3-D Secure session); only postpaid rates can be booked in this release.

## Not in this release

Automated changes (manual-assistance state is shown), card payments (prepaid/guarantee cars, card-only stays), infants,
passport/ID documents, combined checkout, loyalty-balance retrieval, accommodation-ID hotel search (not documented), RLS policies for
the `duffel_*` tables (authorization is enforced in the service layer).

## Tests

`python -m unittest tests.test_duffel_integration -v` — mocked provider responses and a fake data layer; no network/DB.
