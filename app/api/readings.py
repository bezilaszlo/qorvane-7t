from datetime import UTC, datetime

from fastapi import APIRouter, status
from sqlalchemy import ARRAY, DateTime, Double, Text, bindparam, func, select
from sqlalchemy.dialects.postgresql import insert

from app.db import ConnDep
from app.models import readings
from app.schemas import IngestResult, ReadingsBatch

router = APIRouter(prefix="/api/v1", tags=["readings"])


@router.post("/readings", status_code=status.HTTP_201_CREATED)
async def ingest_readings(batch: ReadingsBatch, conn: ConnDep) -> IngestResult:
    points = batch.points(datetime.now(UTC))

    # Stable sort on the key only: consistent lock order across concurrent batches
    # (no deadlocks), and for an in-batch duplicate key the first one sent wins.
    points.sort(key=lambda p: (p.sensor_id, p.metric, p.ts))

    # INSERT INTO readings SELECT unnest(:sensor_ids), unnest(:metrics), ... ON CONFLICT DO NOTHING
    # One array per column: the same 4-param statement at any batch size, prepared once per
    # connection. VALUES would be new SQL per batch size and hit asyncpg's 32767-param cap.
    stmt = (
        insert(readings)
        .from_select(
            ["sensor_id", "metric", "ts", "value"],
            select(
                func.unnest(bindparam("sensor_ids", type_=ARRAY(Text))),
                func.unnest(bindparam("metrics", type_=ARRAY(Text))),
                func.unnest(bindparam("timestamps", type_=ARRAY(DateTime(timezone=True)))),
                func.unnest(bindparam("values", type_=ARRAY(Double))),
            ),
        )
        .on_conflict_do_nothing()
    )
    result = await conn.execute(
        stmt,
        {
            "sensor_ids": [p.sensor_id for p in points],
            "metrics": [p.metric for p in points],
            "timestamps": [p.ts for p in points],
            "values": [p.value for p in points],
        },
    )
    inserted = result.rowcount
    return IngestResult(inserted=inserted, duplicates=len(points) - inserted)
