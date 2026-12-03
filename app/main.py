import os
from contextlib import asynccontextmanager
from datetime import datetime
from enum import Enum
from time import perf_counter

import psycopg
from fastapi import FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, Field, field_validator

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://intake:localdev@localhost:5432/supplier_intake",
)

REQUESTS = Counter(
    "http_requests_total",
    "Total HTTP requests",
    ["method", "path", "status"],
)
REQUEST_DURATION = Histogram(
    "http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["method", "path"],
)

ALLOWED_TRANSITIONS = {
    "received": {"processing", "failed"},
    "processing": {"completed", "failed"},
    "completed": set(),
    "failed": {"processing"},
}


@asynccontextmanager
async def lifespan(_: FastAPI):
    with psycopg.connect(DATABASE_URL) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS deliveries (
                id BIGSERIAL PRIMARY KEY,
                supplier_name TEXT NOT NULL,
                file_name TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'received'
                    CHECK (status IN ('received', 'processing', 'completed', 'failed')),
                received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
    yield


app = FastAPI(
    title="Supplier Data Intake Tracker",
    description="Register supplier file deliveries and track their processing status.",
    lifespan=lifespan,
)


class DeliveryStatus(str, Enum):
    received = "received"
    processing = "processing"
    completed = "completed"
    failed = "failed"


class DeliveryInput(BaseModel):
    supplier_name: str = Field(min_length=1, max_length=120)
    file_name: str = Field(min_length=1, max_length=255)

    @field_validator("supplier_name", "file_name")
    @classmethod
    def strip_and_validate(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


class DeliveryStatusUpdate(BaseModel):
    status: DeliveryStatus


class Delivery(BaseModel):
    id: int
    supplier_name: str
    file_name: str
    status: DeliveryStatus
    received_at: datetime
    updated_at: datetime


@app.middleware("http")
async def collect_request_metrics(request: Request, call_next):
    started_at = perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        route = request.scope.get("route")
        path = getattr(route, "path", "unmatched")
        labels = (request.method, path)
        REQUESTS.labels(*labels, str(status)).inc()
        REQUEST_DURATION.labels(*labels).observe(perf_counter() - started_at)


@app.get("/health/live")
def liveness():
    return {"status": "ok"}


@app.get("/health/ready")
def readiness():
    try:
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT 1")
    except psycopg.Error as error:
        raise HTTPException(status_code=503, detail="database unavailable") from error
    return {"status": "ready", "database": "ok"}


@app.post("/deliveries", response_model=Delivery, status_code=201)
def create_delivery(delivery: DeliveryInput):
    with psycopg.connect(DATABASE_URL) as connection:
        row = connection.execute(
            """
            INSERT INTO deliveries (supplier_name, file_name)
            VALUES (%s, %s)
            RETURNING id, supplier_name, file_name, status, received_at, updated_at
            """,
            (delivery.supplier_name, delivery.file_name),
        ).fetchone()
    return Delivery(
        id=row[0],
        supplier_name=row[1],
        file_name=row[2],
        status=row[3],
        received_at=row[4],
        updated_at=row[5],
    )


@app.get("/deliveries", response_model=list[Delivery])
def list_deliveries(
    status: DeliveryStatus | None = None,
    limit: int = Query(default=20, ge=1, le=100),
):
    with psycopg.connect(DATABASE_URL) as connection:
        if status is None:
            rows = connection.execute(
                """
                SELECT id, supplier_name, file_name, status, received_at, updated_at
                FROM deliveries
                ORDER BY id DESC
                LIMIT %s
                """,
                (limit,),
            ).fetchall()
        else:
            rows = connection.execute(
                """
                SELECT id, supplier_name, file_name, status, received_at, updated_at
                FROM deliveries
                WHERE status = %s
                ORDER BY id DESC
                LIMIT %s
                """,
                (status.value, limit),
            ).fetchall()
    return [
        Delivery(
            id=row[0],
            supplier_name=row[1],
            file_name=row[2],
            status=row[3],
            received_at=row[4],
            updated_at=row[5],
        )
        for row in rows
    ]


@app.patch("/deliveries/{delivery_id}/status", response_model=Delivery)
def update_delivery_status(
    update: DeliveryStatusUpdate,
    delivery_id: int = Path(ge=1),
):
    with psycopg.connect(DATABASE_URL) as connection:
        current = connection.execute(
            "SELECT status FROM deliveries WHERE id = %s FOR UPDATE",
            (delivery_id,),
        ).fetchone()
        if current is None:
            raise HTTPException(status_code=404, detail="delivery not found")
        if update.status.value not in ALLOWED_TRANSITIONS[current[0]]:
            raise HTTPException(
                status_code=409,
                detail=f"cannot change status from {current[0]} to {update.status.value}",
            )
        row = connection.execute(
            """
            UPDATE deliveries
            SET status = %s, updated_at = now()
            WHERE id = %s
            RETURNING id, supplier_name, file_name, status, received_at, updated_at
            """,
            (update.status.value, delivery_id),
        ).fetchone()
    return Delivery(
        id=row[0],
        supplier_name=row[1],
        file_name=row[2],
        status=row[3],
        received_at=row[4],
        updated_at=row[5],
    )


@app.get("/metrics", include_in_schema=False)
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
