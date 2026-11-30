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

    # One array per column, unnested back into rows by Postgres. A multi-row VALUES
    # would need 4 binds per point and exceed asyncpg's 32767-argument cap.
    # ON CONFLICT skips keys already stored or repeated in the batch, so rowcount
    # is the number actually inserted.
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
