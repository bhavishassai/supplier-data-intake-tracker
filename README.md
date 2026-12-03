# Supplier Data Intake Tracker

A small API for a practical data-exchange workflow: register when a supplier
sends a file, then track the delivery through `received`, `processing`,
`completed`, or `failed`. It stores delivery metadata in PostgreSQL; it does not
upload or process the file itself.

The service also includes separate liveness/readiness checks and Prometheus
request metrics.

## Run locally

Requires Docker Compose.

```sh
docker compose up --build
```

- API and interactive docs: <http://localhost:8000/docs>
- Liveness: <http://localhost:8000/health/live>
- Database readiness: <http://localhost:8000/health/ready>
- Prometheus: <http://localhost:9090>

Register a supplier delivery:

```sh
curl -X POST http://localhost:8000/deliveries \
  -H 'Content-Type: application/json' \
  -d '{"supplier_name":"Acme Textiles","file_name":"daily-inventory.csv"}'
```

Use the ID returned by the first request to update the delivery, then list it:

```sh
DELIVERY_ID=1 # replace 1 with the ID returned by the POST request
curl -X PATCH "http://localhost:8000/deliveries/${DELIVERY_ID}/status" \
  -H 'Content-Type: application/json' \
  -d '{"status":"processing"}'
curl -X PATCH "http://localhost:8000/deliveries/${DELIVERY_ID}/status" \
  -H 'Content-Type: application/json' \
  -d '{"status":"completed"}'
curl 'http://localhost:8000/deliveries?status=completed'
```

Allowed transitions are `received` to `processing` or `failed`, and
`processing` to `completed` or `failed`. A failed delivery can be retried by
moving it back to `processing`; completed deliveries are terminal. The API
returns HTTP 409 for an invalid transition and HTTP 404 for an unknown delivery.

In Prometheus, query `http_requests_total` or
`http_request_duration_seconds` to inspect service traffic and latency.
To demonstrate dependency-aware readiness, stop PostgreSQL with
`docker compose stop db` and request `/health/ready`; the API returns HTTP 503.
Restore it with `docker compose start db`.

The Compose file uses a local demo password and is not intended for production.
`docker compose down -v` removes the database volume and its stored deliveries.
