from __future__ import annotations

import os
from typing import Any

import psycopg
from psycopg.rows import dict_row
from fastapi import FastAPI, Query

# No fallback to the legacy administrative/ingestion connection.
def connect() -> psycopg.Connection:
    return psycopg.connect(
        host="db",
        port=5432,
        dbname="humboldt",
        user="humboldt_research",
        password=os.environ["RESEARCH_DB_PASSWORD"],
        connect_timeout=5,
        options="-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=2000",
    )


app = FastAPI(
    title="Humboldt Structured Public Records Research API",
    description=(
        "Read-only API over ingested Humboldt County public records. "
        "No state-changing endpoints are exposed."
    ),
    version="1.0.0",
)


def _fetch_all(sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    with connect() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, params)
            return list(cur.fetchall())


@app.get("/health")
def health() -> dict[str, Any]:
    rows = _fetch_all(
        """
        SELECT
            (SELECT count(event_id) FROM gov.meetings) AS meetings,
            (SELECT count(event_item_id) FROM gov.agenda_items) AS agenda_items,
            (SELECT count(object_id) FROM gis.residential_zoning) AS zoning_features,
            (SELECT count(id) FROM core.documents) AS documents,
            (
                SELECT max(finished_at)
                FROM audit.ingest_runs
                WHERE status = 'success'
            ) AS last_successful_ingest
        """
    )
    return {"status": "ok", **rows[0]}


@app.get("/v1/meetings")
def meetings(
    days_back: int = Query(default=90, ge=1, le=3650),
    limit: int = Query(default=50, ge=1, le=200),
) -> list[dict[str, Any]]:
    return _fetch_all(
        """
        SELECT
            event_id,
            body_name,
            event_date,
            event_time,
            location,
            agenda_status,
            minutes_status,
            agenda_url,
            minutes_url,
            video_url,
            insite_url
        FROM gov.meetings
        WHERE event_date >= CURRENT_DATE - (%s * INTERVAL '1 day')
          AND event_date <= CURRENT_DATE
        ORDER BY event_date DESC, event_id DESC
        LIMIT %s
        """,
        (days_back, limit),
    )


@app.get("/v1/agenda/search")
def agenda_search(
    q: str = Query(min_length=2, max_length=200),
    limit: int = Query(default=25, ge=1, le=100),
) -> list[dict[str, Any]]:
    pattern = f"%{q}%"
    return _fetch_all(
        """
        SELECT
            i.event_item_id,
            i.agenda_number,
            i.agenda_sequence,
            i.title,
            i.agenda_note,
            i.minutes_note,
            i.action_name,
            i.action_text,
            m.event_id,
            m.body_name,
            m.event_date,
            m.agenda_url,
            m.minutes_url,
            m.insite_url
        FROM gov.agenda_items AS i
        JOIN gov.meetings AS m
          ON m.event_id = i.meeting_event_id
        WHERE COALESCE(i.title, '') ILIKE %s
           OR COALESCE(i.agenda_note, '') ILIKE %s
           OR COALESCE(i.minutes_note, '') ILIKE %s
           OR COALESCE(i.action_text, '') ILIKE %s
        ORDER BY m.event_date DESC, i.agenda_sequence NULLS LAST
        LIMIT %s
        """,
        (pattern, pattern, pattern, pattern, limit),
    )


@app.get("/v1/ingest-runs")
def ingest_runs(
    limit: int = Query(default=20, ge=1, le=100),
) -> list[dict[str, Any]]:
    return _fetch_all(
        """
        SELECT
            r.id,
            s.source_key,
            s.name AS source_name,
            r.started_at,
            r.finished_at,
            r.status,
            r.records_seen,
            r.records_written
        FROM audit.ingest_runs AS r
        LEFT JOIN core.sources AS s
          ON s.id = r.source_id
        ORDER BY r.started_at DESC
        LIMIT %s
        """,
        (limit,),
    )
