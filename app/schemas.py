from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal, NamedTuple, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

SENSOR_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"
METRIC_PATTERN = r"^[a-z][a-z0-9_]{0,31}$"
MAX_READINGS = 1000
MAX_POINTS = 10_000
MIN_TS = datetime(1970, 1, 1, tzinfo=UTC)
MAX_FUTURE = timedelta(minutes=5)

SensorId = Annotated[str, StringConstraints(pattern=SENSOR_ID_PATTERN)]
Metric = Annotated[str, StringConstraints(pattern=METRIC_PATTERN)]
FiniteFloat = Annotated[float, Field(allow_inf_nan=False)]
Stat = Literal["min", "max", "sum", "avg"]


class Point(NamedTuple):
    sensor_id: str
    metric: str
    ts: datetime
    value: float


class Reading(BaseModel):
    sensor_id: SensorId
    # Required, not server-stamped: a retry must resend the same ts to be seen as a duplicate.
    ts: AwareDatetime
    metrics: Annotated[dict[Metric, FiniteFloat], Field(min_length=1)]

    @field_validator("ts")
    @classmethod
    def _ts_in_range(cls, ts: datetime) -> datetime:
        if ts < MIN_TS:
            raise PydanticCustomError("value_error", "timestamp must not be before 1970-01-01")
        if ts > datetime.now(UTC) + MAX_FUTURE:
            raise PydanticCustomError(
                "value_error", "timestamp must not be more than 5 minutes in the future"
            )
        return ts


class ReadingsBatch(BaseModel):
    readings: Annotated[list[Reading], Field(min_length=1, max_length=MAX_READINGS)]

    @model_validator(mode="after")
    def _cap_points(self) -> Self:
        if sum(len(r.metrics) for r in self.readings) > MAX_POINTS:
            raise ValueError(f"at most {MAX_POINTS} metric points per request")
        return self

    def points(self) -> list[Point]:
        """One point per metric of each reading."""
        return [
            Point(r.sensor_id, metric, r.ts, value)
            for r in self.readings
            for metric, value in r.metrics.items()
        ]


class IngestResult(BaseModel):
    inserted: int
    duplicates: int


class StatRow(BaseModel):
    sensor_id: str
    metric: str
    value: float
    count: int


class StatsResponse(BaseModel):
    stat: Stat
    start: datetime
    end: datetime
    results: list[StatRow]


class SensorMetric(BaseModel):
    sensor_id: str
    metric: str


class SensorsResponse(BaseModel):
    sensors: list[SensorMetric]
