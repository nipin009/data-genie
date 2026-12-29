"""Load NYC Open Data into Postgres as Data Genie's live dataset, and keep it fresh.

Eight public feeds of the City of New York (data.cityofnewyork.us, updated
daily) become a normalized 19-table warehouse: 311 service requests, vehicle
collisions with their vehicles and people, restaurant inspections, housing
violations and complaints, and building permits, around shared dimensions
(calendar, boroughs, zip codes, agencies, complaint types, buildings, restaurants).

    createdb -h /tmp nyc
    python -m scripts.load_nyc --replace --database-url "postgresql://$USER@/nyc?host=/tmp"   # full load
    python -m scripts.load_nyc --refresh --database-url ...                                  # daily, incremental

Refresh asks each feed only for rows whose ``:updated_at`` is newer than the
last sync, so it also picks up changes to old rows (a 311 request being
closed), and upserts them. Each feed is applied in its own transaction and
queries keep working meanwhile. Rows the city deletes are not removed; run a
full load now and then for that.

Left out on purpose: phone numbers, names of permit applicants and owners,
apartment numbers and free-text descriptions.
"""
import argparse
import os
import queue
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Dict, List, Tuple

BASE = "https://data.cityofnewyork.us/resource"
DEFAULT_SINCE = date(2025, 1, 1)
PAGE_LIMIT = 5_000_000
LOCK_KEY = 7205501  # advisory lock: one sync at a time


@dataclass(frozen=True)
class Feed:
    name: str
    dataset: str
    date_column: str
    columns: Tuple[str, ...]
    slice_days: int
    # Rows without a date in range that are still wanted (restaurants not inspected yet).
    extra_where: str = ""


FEEDS: Tuple[Feed, ...] = (
    Feed("requests", "erm2-nwe9", "created_date",
         ("unique_key", "created_date", "closed_date", "agency", "agency_name", "complaint_type", "descriptor",
          "location_type", "incident_zip", "borough", "status", "open_data_channel_type", "community_board",
          "council_district", "police_precinct"), 7),
    Feed("crashes", "h9gi-nx95", "crash_date",
         ("collision_id", "crash_date", "crash_time", "borough", "zip_code", "on_street_name", "cross_street_name",
          "number_of_persons_injured", "number_of_persons_killed", "number_of_pedestrians_injured",
          "number_of_pedestrians_killed", "number_of_cyclist_injured", "number_of_cyclist_killed",
          "number_of_motorist_injured", "number_of_motorist_killed", "contributing_factor_vehicle_1"), 120),
    Feed("crash_vehicles", "bm4k-52h4", "crash_date",
         ("unique_id", "collision_id", "vehicle_type", "vehicle_make", "vehicle_year", "state_registration",
          "travel_direction", "pre_crash", "vehicle_occupants", "driver_license_status", "contributing_factor_1"), 120),
    Feed("crash_people", "f55k-p6yu", "crash_date",
         ("unique_id", "collision_id", "person_type", "person_injury", "person_age", "person_sex", "ejection",
          "position_in_vehicle", "safety_equipment", "bodily_injury"), 120),
    Feed("restaurants", "43nn-pn8j", "inspection_date",
         ("camis", "dba", "boro", "street", "zipcode", "cuisine_description", "inspection_date", "action",
          "violation_code", "violation_description", "critical_flag", "score", "grade", "inspection_type"), 180,
         "inspection_date < '1901-01-01'"),
    Feed("housing_violations", "wvxf-dwi5", "inspectiondate",
         ("violationid", "buildingid", "boro", "housenumber", "streetname", "zip", "class", "inspectiondate",
          "novissueddate", "currentstatus", "currentstatusdate", "violationstatus", "rentimpairing", "nta",
          "councildistrict"), 60),
    Feed("housing_complaints", "ygpa-z7cr", "received_date",
         ("problem_id", "complaint_id", "building_id", "borough", "house_number", "street_name", "post_code",
          "received_date", "space_type", "unit_type", "type", "major_category", "minor_category", "complaint_status",
          "complaint_status_date", "problem_status", "problem_status_date", "nta", "council_district"), 60),
    Feed("permits", "rbx6-tga4", "issued_date",
         ("job_filing_number", "work_permit", "sequence_number", "borough", "zip_code", "work_type", "filing_reason",
          "permit_status", "approved_date", "issued_date", "expired_date", "estimated_job_costs",
          "applicant_business_name", "nta"), 120),
)

TABLES = ("calendar", "boroughs", "zip_codes", "agencies", "complaint_types", "service_requests", "crashes",
          "crash_vehicles", "crash_people", "restaurants", "restaurant_inspections", "health_violation_codes",
          "inspection_violations", "buildings", "housing_violations", "housing_complaints", "housing_problems",
          "building_permits", "permit_work_types")

DDL = """
CREATE TABLE calendar (
  date_key date PRIMARY KEY, year int NOT NULL, quarter int NOT NULL, month int NOT NULL, month_name text NOT NULL,
  month_start date NOT NULL, week_start date NOT NULL, day_name text NOT NULL, is_weekend boolean NOT NULL);
CREATE TABLE boroughs (borough_id int PRIMARY KEY, borough_name text NOT NULL UNIQUE, population_2020 int NOT NULL);
CREATE TABLE zip_codes (zip_code text PRIMARY KEY, borough_id int REFERENCES boroughs);
CREATE TABLE agencies (agency_code text PRIMARY KEY, agency_name text NOT NULL);
CREATE TABLE complaint_types (complaint_type_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY, complaint_type text NOT NULL,
  complaint_group text GENERATED ALWAYS AS (btrim(split_part(complaint_type, ' - ', 1))) STORED);
CREATE UNIQUE INDEX ux_complaint_types_name ON complaint_types (upper(complaint_type));
CREATE TABLE service_requests (
  request_id bigint PRIMARY KEY, created_date date NOT NULL REFERENCES calendar, created_at timestamp NOT NULL,
  closed_at timestamp, resolution_hours numeric(12,2), agency_code text REFERENCES agencies,
  complaint_type_id int REFERENCES complaint_types, descriptor text, location_type text,
  zip_code text REFERENCES zip_codes, borough_id int REFERENCES boroughs, status text, channel text,
  community_board text, council_district int, police_precinct int);
CREATE TABLE crashes (
  crash_id text PRIMARY KEY, crash_date date NOT NULL REFERENCES calendar, crash_hour int,
  borough_id int REFERENCES boroughs, zip_code text REFERENCES zip_codes, on_street text, cross_street text,
  persons_injured int, persons_killed int, pedestrians_injured int, pedestrians_killed int, cyclists_injured int,
  cyclists_killed int, motorists_injured int, motorists_killed int, primary_factor text);
CREATE TABLE crash_vehicles (
  crash_vehicle_id text PRIMARY KEY, crash_id text NOT NULL REFERENCES crashes, crash_date date NOT NULL REFERENCES calendar,
  borough_id int REFERENCES boroughs, vehicle_type text, vehicle_make text,
  vehicle_year int, state_registration text, travel_direction text, pre_crash_action text, occupants int,
  driver_license_status text, contributing_factor text);
CREATE TABLE crash_people (
  crash_person_id text PRIMARY KEY, crash_id text NOT NULL REFERENCES crashes, crash_date date NOT NULL REFERENCES calendar,
  borough_id int REFERENCES boroughs, person_type text, injury_status text,
  age int, sex text, ejection text, seat_position text, safety_equipment text, injured_body_part text);
CREATE TABLE restaurants (
  restaurant_id bigint PRIMARY KEY, restaurant_name text, cuisine text, street text,
  borough_id int REFERENCES boroughs, zip_code text REFERENCES zip_codes);
CREATE TABLE restaurant_inspections (
  inspection_id text PRIMARY KEY, restaurant_id bigint NOT NULL REFERENCES restaurants,
  inspection_date date NOT NULL REFERENCES calendar, borough_id int REFERENCES boroughs, inspection_type text, action text, score int, grade text);
CREATE TABLE health_violation_codes (violation_code text PRIMARY KEY, violation_description text);
CREATE TABLE inspection_violations (
  inspection_id text NOT NULL REFERENCES restaurant_inspections, violation_code text NOT NULL REFERENCES health_violation_codes,
  inspection_date date NOT NULL REFERENCES calendar, borough_id int REFERENCES boroughs, severity text,
  PRIMARY KEY (inspection_id, violation_code));
CREATE TABLE buildings (
  building_id bigint PRIMARY KEY, building_address text, borough_id int REFERENCES boroughs,
  zip_code text REFERENCES zip_codes, neighborhood text, council_district int);
CREATE TABLE housing_violations (
  violation_id bigint PRIMARY KEY, building_id bigint NOT NULL REFERENCES buildings,
  inspection_date date NOT NULL REFERENCES calendar, borough_id int REFERENCES boroughs, violation_class text, violation_status text, current_status text,
  status_date date, notice_issued_date date, rent_impairing boolean);
CREATE TABLE housing_complaints (
  complaint_id bigint PRIMARY KEY, building_id bigint NOT NULL REFERENCES buildings,
  received_date date NOT NULL REFERENCES calendar, borough_id int REFERENCES boroughs, complaint_status text, status_date date);
CREATE TABLE housing_problems (
  problem_id bigint PRIMARY KEY, complaint_id bigint NOT NULL REFERENCES housing_complaints,
  received_date date NOT NULL REFERENCES calendar, borough_id int REFERENCES boroughs, urgency text,
  major_category text, minor_category text, space_type text, unit_type text, problem_status text, status_date date);
CREATE TABLE building_permits (
  permit_id text PRIMARY KEY, job_filing_number text, issued_date date NOT NULL REFERENCES calendar, approved_date date,
  expired_date date, borough_id int REFERENCES boroughs, zip_code text REFERENCES zip_codes, neighborhood text,
  filing_reason text, permit_status text, estimated_cost numeric(16,2), contractor text);
CREATE TABLE permit_work_types (
  permit_id text NOT NULL REFERENCES building_permits, work_type text NOT NULL, PRIMARY KEY (permit_id, work_type));
CREATE TABLE IF NOT EXISTS datagenie_sync_state (
  feed text PRIMARY KEY, watermark text NOT NULL, synced_at timestamptz NOT NULL, rows_applied bigint NOT NULL);
"""

# Created after the bulk load: building them once is much faster than maintaining them.
INDEXES = """
CREATE INDEX IF NOT EXISTS ix_sr_created ON service_requests (created_date);
CREATE INDEX IF NOT EXISTS ix_sr_type_date ON service_requests (complaint_type_id, created_date);
CREATE INDEX IF NOT EXISTS ix_sr_agency_date ON service_requests (agency_code, created_date);
CREATE INDEX IF NOT EXISTS ix_sr_zip ON service_requests (zip_code);
CREATE INDEX IF NOT EXISTS ix_crashes_date ON crashes (crash_date);
CREATE INDEX IF NOT EXISTS ix_crash_vehicles_crash ON crash_vehicles (crash_id);
CREATE INDEX IF NOT EXISTS ix_crash_people_crash ON crash_people (crash_id);
CREATE INDEX IF NOT EXISTS ix_ri_restaurant ON restaurant_inspections (restaurant_id);
CREATE INDEX IF NOT EXISTS ix_ri_date ON restaurant_inspections (inspection_date);
CREATE INDEX IF NOT EXISTS ix_iv_code ON inspection_violations (violation_code);
CREATE INDEX IF NOT EXISTS ix_hv_building ON housing_violations (building_id);
CREATE INDEX IF NOT EXISTS ix_hv_date ON housing_violations (inspection_date);
CREATE INDEX IF NOT EXISTS ix_hc_building ON housing_complaints (building_id);
CREATE INDEX IF NOT EXISTS ix_hc_date ON housing_complaints (received_date);
CREATE INDEX IF NOT EXISTS ix_hp_complaint ON housing_problems (complaint_id);
CREATE INDEX IF NOT EXISTS ix_cv_date ON crash_vehicles (crash_date);
CREATE INDEX IF NOT EXISTS ix_cp_date ON crash_people (crash_date);
CREATE INDEX IF NOT EXISTS ix_iv_date ON inspection_violations (inspection_date);
CREATE INDEX IF NOT EXISTS ix_hp_date ON housing_problems (received_date);
CREATE INDEX IF NOT EXISTS ix_bp_date ON building_permits (issued_date);
CREATE INDEX IF NOT EXISTS ix_pwt_type ON permit_work_types (work_type);
"""

# Cleaning helpers, session-local. The feeds spell boroughs, zips and numbers in several ways.
HELPERS = r"""
CREATE OR REPLACE FUNCTION pg_temp.boro(v text) RETURNS int IMMUTABLE LANGUAGE sql AS $$
  SELECT CASE WHEN upper(v) LIKE 'MANHATTAN%' THEN 1 WHEN upper(v) LIKE 'BRONX%' THEN 2
              WHEN upper(v) LIKE 'BROOKLYN%' THEN 3 WHEN upper(v) LIKE 'QUEENS%' THEN 4
              WHEN upper(v) LIKE 'STATEN IS%' THEN 5 END $$;
CREATE OR REPLACE FUNCTION pg_temp.zip(v text) RETURNS text IMMUTABLE LANGUAGE sql AS $$
  SELECT CASE WHEN v ~ '^1[01][0-9]{3}([-.].*)?$' THEN left(v, 5) END $$;
CREATE OR REPLACE FUNCTION pg_temp.num(v text) RETURNS numeric IMMUTABLE LANGUAGE sql AS $$
  SELECT CASE WHEN v ~ '^-?[0-9]+(\.[0-9]+)?$' AND length(v) <= 14 THEN v::numeric END $$;
CREATE OR REPLACE FUNCTION pg_temp.whole(v text, lo int, hi int) RETURNS int IMMUTABLE LANGUAGE sql AS $$
  SELECT CASE WHEN pg_temp.num(v) BETWEEN lo AND hi THEN pg_temp.num(v)::int END $$;
CREATE OR REPLACE FUNCTION pg_temp.txt(v text) RETURNS text IMMUTABLE LANGUAGE sql AS $$
  SELECT CASE WHEN upper(btrim(v)) IN ('', 'N/A', 'NA', 'NULL', 'UNSPECIFIED') THEN NULL ELSE btrim(v) END $$;
CREATE OR REPLACE FUNCTION pg_temp.precinct(v text) RETURNS int IMMUTABLE LANGUAGE sql AS $$
  SELECT pg_temp.whole(substring(v from '[0-9]+'), 1, 200) $$;
"""


def _zips(staging: str, zip_col: str, boro_col: str) -> str:
    """Add the zip codes a feed mentions, each with the borough most of its rows name."""
    return f"""
    INSERT INTO zip_codes (zip_code, borough_id)
    SELECT DISTINCT ON (z) z, b FROM (
      SELECT pg_temp.zip({zip_col}) z, pg_temp.boro({boro_col}) b, count(*) n FROM {staging} GROUP BY 1, 2) s
    WHERE z IS NOT NULL ORDER BY z, (b IS NULL), n DESC
    ON CONFLICT (zip_code) DO UPDATE SET borough_id = EXCLUDED.borough_id
      WHERE zip_codes.borough_id IS NULL AND EXCLUDED.borough_id IS NOT NULL"""


def _upsert(table: str, key: str, columns: List[str], select: str) -> str:
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in columns if c != key)
    return f"INSERT INTO {table} ({', '.join(columns)}) {select} ON CONFLICT ({key}) DO UPDATE SET {updates}"


def _buildings(staging: str, bid: str, boro: str, number: str, street: str, zip_col: str, council: str) -> str:
    return _upsert(
        "buildings", "building_id",
        ["building_id", "building_address", "borough_id", "zip_code", "neighborhood", "council_district"],
        f"SELECT DISTINCT ON ({bid}::bigint) {bid}::bigint, pg_temp.txt(concat_ws(' ', {number}, {street})), "
        f"pg_temp.boro({boro}), pg_temp.zip({zip_col}), pg_temp.txt(nta), pg_temp.whole({council}, 1, 60) "
        f"FROM {staging} WHERE {bid} ~ '^[0-9]+$' ORDER BY {bid}::bigint, updated_at DESC")


# Statements per feed, run in order in one transaction. {s} is the feed's staging table.
TRANSFORMS: Dict[str, List[str]] = {
    "requests": [
        """INSERT INTO agencies SELECT DISTINCT ON (agency) agency, coalesce(pg_temp.txt(agency_name), agency) FROM {s}
           WHERE pg_temp.txt(agency) IS NOT NULL ORDER BY agency, updated_at DESC
           ON CONFLICT (agency_code) DO NOTHING""",
        """INSERT INTO complaint_types (complaint_type)
           SELECT DISTINCT ON (upper(btrim(complaint_type))) btrim(complaint_type) FROM {s}
           WHERE pg_temp.txt(complaint_type) IS NOT NULL
           ORDER BY upper(btrim(complaint_type)), (btrim(complaint_type) = upper(btrim(complaint_type))), complaint_type
           ON CONFLICT DO NOTHING""",
        _zips("{s}", "incident_zip", "borough"),
        _upsert("service_requests", "request_id",
                ["request_id", "created_date", "created_at", "closed_at", "resolution_hours", "agency_code",
                 "complaint_type_id", "descriptor", "location_type", "zip_code", "borough_id", "status", "channel",
                 "community_board", "council_district", "police_precinct"],
                """SELECT DISTINCT ON (unique_key::bigint) unique_key::bigint, created_date::timestamp::date,
                          created_date::timestamp, closed_date::timestamp,
                          CASE WHEN closed_date::timestamp >= created_date::timestamp THEN
                            round(extract(epoch FROM closed_date::timestamp - created_date::timestamp) / 3600, 2) END,
                          pg_temp.txt(agency), t.complaint_type_id, pg_temp.txt(descriptor), pg_temp.txt(location_type),
                          pg_temp.zip(incident_zip), pg_temp.boro(borough), pg_temp.txt(status),
                          pg_temp.txt(open_data_channel_type), pg_temp.txt(community_board),
                          pg_temp.whole(council_district, 1, 60), pg_temp.precinct(police_precinct)
                   FROM {s} s LEFT JOIN complaint_types t ON upper(t.complaint_type) = upper(btrim(s.complaint_type))
                   ORDER BY unique_key::bigint, updated_at DESC"""),
    ],
    "crashes": [
        _zips("{s}", "zip_code", "borough"),
        _upsert("crashes", "crash_id",
                ["crash_id", "crash_date", "crash_hour", "borough_id", "zip_code", "on_street", "cross_street",
                 "persons_injured", "persons_killed", "pedestrians_injured", "pedestrians_killed", "cyclists_injured",
                 "cyclists_killed", "motorists_injured", "motorists_killed", "primary_factor"],
                """SELECT DISTINCT ON (collision_id) collision_id, crash_date::timestamp::date,
                          pg_temp.whole(split_part(crash_time, ':', 1), 0, 23), pg_temp.boro(borough),
                          pg_temp.zip(zip_code), pg_temp.txt(on_street_name), pg_temp.txt(cross_street_name),
                          pg_temp.num(number_of_persons_injured)::int, pg_temp.num(number_of_persons_killed)::int,
                          pg_temp.num(number_of_pedestrians_injured)::int, pg_temp.num(number_of_pedestrians_killed)::int,
                          pg_temp.num(number_of_cyclist_injured)::int, pg_temp.num(number_of_cyclist_killed)::int,
                          pg_temp.num(number_of_motorist_injured)::int, pg_temp.num(number_of_motorist_killed)::int,
                          pg_temp.txt(contributing_factor_vehicle_1)
                   FROM {s} WHERE collision_id IS NOT NULL ORDER BY collision_id, updated_at DESC"""),
        # Vehicles and people repeat the crash's date and borough: keep them equal when a crash is corrected.
        *[f"""UPDATE {child} d SET crash_date = c.crash_date, borough_id = c.borough_id FROM crashes c
              WHERE d.crash_id = c.crash_id AND c.crash_id IN (SELECT collision_id FROM {{s}})
                AND (d.crash_date, d.borough_id) IS DISTINCT FROM (c.crash_date, c.borough_id)"""
          for child in ("crash_vehicles", "crash_people")],
    ],
    "crash_vehicles": [
        _upsert("crash_vehicles", "crash_vehicle_id",
                ["crash_vehicle_id", "crash_id", "crash_date", "borough_id", "vehicle_type", "vehicle_make", "vehicle_year", "state_registration",
                 "travel_direction", "pre_crash_action", "occupants", "driver_license_status", "contributing_factor"],
                """SELECT DISTINCT ON (unique_id) unique_id, collision_id, c.crash_date, c.borough_id, pg_temp.txt(vehicle_type),
                          pg_temp.txt(split_part(vehicle_make, ' -', 1)), pg_temp.whole(vehicle_year, 1900, 2100),
                          pg_temp.txt(state_registration), pg_temp.txt(travel_direction), pg_temp.txt(pre_crash),
                          pg_temp.whole(vehicle_occupants, 0, 200), pg_temp.txt(driver_license_status),
                          pg_temp.txt(contributing_factor_1)
                   FROM {s} s JOIN crashes c ON c.crash_id = s.collision_id ORDER BY unique_id, updated_at DESC"""),
    ],
    "crash_people": [
        _upsert("crash_people", "crash_person_id",
                ["crash_person_id", "crash_id", "crash_date", "borough_id", "person_type", "injury_status", "age", "sex", "ejection",
                 "seat_position", "safety_equipment", "injured_body_part"],
                """SELECT DISTINCT ON (unique_id) unique_id, collision_id, c.crash_date, c.borough_id, pg_temp.txt(person_type),
                          pg_temp.txt(person_injury), pg_temp.whole(person_age, 0, 115), pg_temp.txt(person_sex),
                          pg_temp.txt(s.ejection), pg_temp.txt(position_in_vehicle), pg_temp.txt(s.safety_equipment),
                          pg_temp.txt(bodily_injury)
                   FROM {s} s JOIN crashes c ON c.crash_id = s.collision_id ORDER BY unique_id, updated_at DESC"""),
    ],
    "restaurants": [
        _zips("{s}", "zipcode", "boro"),
        _upsert("restaurants", "restaurant_id",
                ["restaurant_id", "restaurant_name", "cuisine", "street", "borough_id", "zip_code"],
                """SELECT DISTINCT ON (camis::bigint) camis::bigint, pg_temp.txt(dba), pg_temp.txt(cuisine_description),
                          pg_temp.txt(street), pg_temp.boro(boro), pg_temp.zip(zipcode)
                   FROM {s} ORDER BY camis::bigint, updated_at DESC"""),
        """INSERT INTO health_violation_codes SELECT DISTINCT ON (violation_code) violation_code,
             pg_temp.txt(violation_description) FROM {s} WHERE pg_temp.txt(violation_code) IS NOT NULL
           ORDER BY violation_code, inspection_date DESC
           ON CONFLICT (violation_code) DO UPDATE SET violation_description = EXCLUDED.violation_description""",
        "CREATE TEMP TABLE insp ON COMMIT DROP AS SELECT *, md5(concat_ws('|', camis, inspection_date, inspection_type)) "
        "AS inspection_id FROM {s} WHERE inspection_date >= '2000' AND pg_temp.txt(inspection_type) IS NOT NULL",
        _upsert("restaurant_inspections", "inspection_id",
                ["inspection_id", "restaurant_id", "inspection_date", "borough_id", "inspection_type", "action", "score", "grade"],
                """SELECT inspection_id, min(camis::bigint), min(inspection_date::timestamp::date),
                          min(pg_temp.boro(boro)), min(inspection_type), min(pg_temp.txt(action)), max(pg_temp.whole(score, 0, 500)), min(pg_temp.txt(grade))
                   FROM insp GROUP BY inspection_id"""),
        """INSERT INTO inspection_violations (inspection_id, violation_code, inspection_date, borough_id, severity)
           SELECT inspection_id, violation_code, min(inspection_date::timestamp::date), min(pg_temp.boro(boro)),
                  min(pg_temp.txt(critical_flag))
           FROM insp WHERE pg_temp.txt(violation_code) IS NOT NULL GROUP BY 1, 2
           ON CONFLICT (inspection_id, violation_code) DO UPDATE SET severity = EXCLUDED.severity""",
    ],
    "housing_violations": [
        _zips("{s}", "zip", "boro"),
        _buildings("{s}", "buildingid", "boro", "housenumber", "streetname", "zip", "councildistrict"),
        _upsert("housing_violations", "violation_id",
                ["violation_id", "building_id", "inspection_date", "borough_id", "violation_class", "violation_status",
                 "current_status", "status_date", "notice_issued_date", "rent_impairing"],
                """SELECT DISTINCT ON (violationid::bigint) violationid::bigint, buildingid::bigint,
                          inspectiondate::timestamp::date, pg_temp.boro(boro), pg_temp.txt("class"), pg_temp.txt(violationstatus),
                          pg_temp.txt(currentstatus), currentstatusdate::timestamp::date, novissueddate::timestamp::date,
                          CASE upper(rentimpairing) WHEN 'Y' THEN true WHEN 'N' THEN false END
                   FROM {s} WHERE buildingid ~ '^[0-9]+$' ORDER BY violationid::bigint, updated_at DESC"""),
    ],
    "housing_complaints": [
        _zips("{s}", "post_code", "borough"),
        _buildings("{s}", "building_id", "borough", "house_number", "street_name", "post_code", "council_district"),
        _upsert("housing_complaints", "complaint_id",
                ["complaint_id", "building_id", "received_date", "borough_id", "complaint_status", "status_date"],
                """SELECT DISTINCT ON (complaint_id::bigint) complaint_id::bigint, building_id::bigint,
                          received_date::timestamp::date, pg_temp.boro(borough), pg_temp.txt(complaint_status),
                          complaint_status_date::timestamp::date
                   FROM {s} WHERE building_id ~ '^[0-9]+$' ORDER BY complaint_id::bigint, updated_at DESC"""),
        _upsert("housing_problems", "problem_id",
                ["problem_id", "complaint_id", "received_date", "borough_id", "urgency", "major_category", "minor_category", "space_type", "unit_type",
                 "problem_status", "status_date"],
                """SELECT DISTINCT ON (problem_id::bigint) problem_id::bigint, complaint_id::bigint, received_date::timestamp::date,
                          pg_temp.boro(borough), pg_temp.txt(type),
                          pg_temp.txt(major_category), pg_temp.txt(minor_category), pg_temp.txt(space_type),
                          pg_temp.txt(unit_type), pg_temp.txt(problem_status), problem_status_date::timestamp::date
                   FROM {s} WHERE building_id ~ '^[0-9]+$' ORDER BY problem_id::bigint, updated_at DESC"""),
    ],
    "permits": [
        _zips("{s}", "zip_code", "borough"),
        "CREATE TEMP TABLE permits ON COMMIT DROP AS SELECT *, concat_ws('-', coalesce(pg_temp.txt(work_permit), "
        "job_filing_number), pg_temp.txt(sequence_number)) AS pid FROM {s}",
        _upsert("building_permits", "permit_id",
                ["permit_id", "job_filing_number", "issued_date", "approved_date", "expired_date", "borough_id",
                 "zip_code", "neighborhood", "filing_reason", "permit_status", "estimated_cost", "contractor"],
                """SELECT DISTINCT ON (pid) pid, job_filing_number, issued_date::timestamp::date,
                          approved_date::timestamp::date, expired_date::timestamp::date, pg_temp.boro(borough),
                          pg_temp.zip(zip_code), pg_temp.txt(nta), pg_temp.txt(filing_reason),
                          pg_temp.txt(permit_status), pg_temp.num(estimated_job_costs), pg_temp.txt(applicant_business_name)
                   FROM permits WHERE pid <> '' ORDER BY pid, updated_at DESC"""),
        # The feed repeats a permit once per kind of work it covers.
        """INSERT INTO permit_work_types SELECT DISTINCT pid, btrim(work_type) FROM permits
           WHERE pid <> '' AND pg_temp.txt(work_type) IS NOT NULL ON CONFLICT DO NOTHING""",
    ],
}


# ---- download --------------------------------------------------------------------------
class FeedError(RuntimeError):
    pass


def _client():
    import httpx
    headers = {"User-Agent": "nyc-open-data-loader", "Accept-Encoding": "gzip"}
    token = os.getenv("SOCRATA_APP_TOKEN", "")  # optional: raises the anonymous rate limit
    if token:
        headers["X-App-Token"] = token
    return httpx.Client(timeout=httpx.Timeout(30, read=300), headers=headers, follow_redirects=True)


def _retry(what: str, call, attempts: int = 5):
    import httpx
    for attempt in range(1, attempts + 1):
        try:
            return call()
        except (httpx.HTTPError, FeedError) as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if attempt == attempts or (status is not None and status < 500 and status not in (408, 429)):
                raise FeedError(f"{what} failed: {exc}") from exc
            time.sleep(min(60, 3 * 2 ** attempt))


def _scalar(client, feed: Feed, select: str, where: str) -> str:
    def call():
        res = client.get(f"{BASE}/{feed.dataset}.json", params={"$select": f"{select} as v", "$where": where})
        res.raise_for_status()
        rows = res.json()
        return str(rows[0].get("v", "")) if rows else ""
    return _retry(f"{feed.name}: {select}", call)


def _download(client, feed: Feed, where: str, path: str) -> None:
    params = {"$select": ",".join(feed.columns) + ",:updated_at as updated_at", "$where": where, "$limit": str(PAGE_LIMIT)}

    def call():
        with client.stream("GET", f"{BASE}/{feed.dataset}.csv", params=params) as res:
            if res.status_code >= 400:
                res.read()
            res.raise_for_status()
            with open(path, "wb") as f:
                for chunk in res.iter_bytes(1 << 16):
                    f.write(chunk)
    _retry(f"{feed.name}: download", call)


def slices(feed: Feed, since: date, until: date) -> List[str]:
    """Date windows covering [since, until), as SoQL conditions, so a big feed downloads in parallel."""
    out, start = [], since
    while start < until:
        end = min(until, start + timedelta(days=feed.slice_days))
        out.append(f"{feed.date_column} >= '{start}' AND {feed.date_column} < '{end}'")
        start = end
    if feed.extra_where:
        out.append(feed.extra_where)
    return out


def feed_scope(feed: Feed, since: date, until: date) -> str:
    where = f"{feed.date_column} >= '{since}' AND {feed.date_column} < '{until}'"
    return f"(({where}) OR {feed.extra_where})" if feed.extra_where else where


# ---- load --------------------------------------------------------------------------------
def _staging(feed: Feed) -> str:
    return f"nyc_staging.{feed.name}"


def _create_staging(cur, feed: Feed) -> None:
    cols = ", ".join(f'"{c}" text' for c in feed.columns + ("updated_at",))
    cur.execute(f"DROP TABLE IF EXISTS {_staging(feed)}")
    cur.execute(f"CREATE UNLOGGED TABLE {_staging(feed)} ({cols})")


def _fill_staging(url: str, jobs: List[Tuple[Feed, str]], workers: int, log) -> None:
    """Download every (feed, condition) and COPY it into the feed's staging table."""
    import psycopg2
    done, lock = [0], threading.Lock()
    conns: "queue.Queue" = queue.Queue()
    for _ in range(workers):
        conns.put(psycopg2.connect(url))
    try:
        with _client() as client, tempfile.TemporaryDirectory() as tmp:
            def run(i: int, feed: Feed, where: str) -> None:
                path = os.path.join(tmp, f"{i}.csv")
                _download(client, feed, where, path)
                conn = conns.get()
                try:
                    with conn, conn.cursor() as cur, open(path, encoding="utf-8") as f:
                        cur.copy_expert(f"COPY {_staging(feed)} FROM STDIN WITH (FORMAT csv, HEADER true)", f)
                finally:
                    conns.put(conn)
                    os.remove(path)
                with lock:
                    done[0] += 1
                    if done[0] % 10 == 0 or done[0] == len(jobs):
                        log(f"  downloaded {done[0]}/{len(jobs)} slices")

            with ThreadPoolExecutor(workers) as pool:
                futures = [pool.submit(run, i, feed, where) for i, (feed, where) in enumerate(jobs)]
                try:
                    for future in as_completed(futures):
                        future.result()
                except BaseException:
                    for future in futures:
                        future.cancel()
                    raise
    finally:
        while not conns.empty():
            conns.get().close()


def _fill_calendar(cur, since: date, until: date) -> None:
    cur.execute("""
        INSERT INTO calendar SELECT d::date, extract(year FROM d), extract(quarter FROM d), extract(month FROM d),
          to_char(d, 'FMMonth'), date_trunc('month', d)::date, date_trunc('week', d)::date, to_char(d, 'FMDay'),
          extract(isodow FROM d) >= 6
        FROM generate_series(%s::date, %s::date, interval '1 day') d ON CONFLICT DO NOTHING""",
                (since, date(until.year, 12, 31)))


def _transform(cur, feed: Feed, log) -> int:
    started = time.time()
    applied = 0
    for statement in TRANSFORMS[feed.name]:
        cur.execute(statement.replace("{s}", _staging(feed)))
        applied = max(applied, cur.rowcount)
    log(f"  {feed.name:<20} {applied:>10,} rows applied  {time.time() - started:5.1f}s")
    return applied


def _save_state(cur, feed: Feed, watermark: str, rows: int) -> None:
    cur.execute("""INSERT INTO datagenie_sync_state VALUES (%s, %s, now(), %s) ON CONFLICT (feed) DO UPDATE SET
                   watermark = EXCLUDED.watermark, synced_at = now(), rows_applied = EXCLUDED.rows_applied""",
                (feed.name, watermark, rows))


def sync(url: str, replace: bool = False, since: date = DEFAULT_SINCE, workers: int = 6, log=print) -> Dict[str, int]:
    """Full load (``replace``) or incremental refresh. Returns rows applied per feed."""
    import psycopg2
    url = url.replace("postgresql+psycopg2://", "postgresql://")
    until = date.today() + timedelta(days=1)
    started = time.time()
    applied: Dict[str, int] = {}
    pg = psycopg2.connect(url)
    try:
        with pg, pg.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,))
            if not cur.fetchone()[0]:
                raise FeedError("another sync is already running")
            cur.execute("CREATE SCHEMA IF NOT EXISTS nyc_staging")
            for feed in FEEDS:
                _create_staging(cur, feed)
            state = {}
            if not replace:
                cur.execute("SELECT to_regclass('datagenie_sync_state')")
                if cur.fetchone()[0] is None:
                    raise FeedError("nothing is loaded yet; run a full load with --replace first")
                cur.execute("SELECT feed, watermark FROM datagenie_sync_state")
                state = dict(cur.fetchall())
                cur.execute("SELECT min(date_key) FROM calendar")
                since = max(since, cur.fetchone()[0])
        # Read the watermark before downloading: a row changed meanwhile is fetched again next time.
        jobs: List[Tuple[Feed, str]] = []
        marks, expected = {}, {}
        with _client() as client:
            for feed in FEEDS:
                scope = feed_scope(feed, since, until)
                marks[feed.name] = _scalar(client, feed, "max(:updated_at)", scope)
                if replace or feed.name not in state:
                    expected[feed.name] = int(_scalar(client, feed, "count(*)", scope) or 0)
                    jobs.extend((feed, where) for where in slices(feed, since, until))
                elif marks[feed.name] > state[feed.name]:
                    jobs.append((feed, f":updated_at > '{state[feed.name]}' AND {scope}"))
        log(f"{'full load' if replace else 'refresh'} from {since}: {len(jobs)} downloads")
        # Smallest first would finish the tail on one connection; biggest feeds have the most slices already.
        _fill_staging(url, jobs, workers, log)

        with pg, pg.cursor() as cur:
            for feed in FEEDS:
                if feed.name in expected:
                    cur.execute(f"SELECT count(*) FROM {_staging(feed)}")
                    got = cur.fetchone()[0]
                    log(f"  {feed.name:<20} {got:>10,} rows downloaded (source reports {expected[feed.name]:,})")
                    if got < expected[feed.name] * 0.995:
                        raise FeedError(f"{feed.name}: only {got} of {expected[feed.name]} rows arrived")
            if replace:
                cur.execute("DROP TABLE IF EXISTS " + ", ".join(TABLES) + " CASCADE")
                cur.execute(DDL)
                cur.execute("INSERT INTO boroughs VALUES (1,'Manhattan',1694251),(2,'Bronx',1472654),"
                            "(3,'Brooklyn',2736074),(4,'Queens',2405464),(5,'Staten Island',495747)")
        touched = {feed.name for feed, _ in jobs}
        with pg.cursor() as cur:
            cur.execute(HELPERS)
            cur.execute("SET work_mem = '256MB'")
            _fill_calendar(cur, since, until)
            pg.commit()
            for feed in FEEDS:  # parents before children: crashes, then their vehicles and people
                if feed.name in touched:
                    applied[feed.name] = _transform(cur, feed, log)
                    _save_state(cur, feed, marks[feed.name], applied[feed.name])
                else:
                    cur.execute("UPDATE datagenie_sync_state SET synced_at = now(), rows_applied = 0 WHERE feed = %s",
                                (feed.name,))
                    applied[feed.name] = 0
                pg.commit()
            if replace:
                log("  indexes ...")
                cur.execute("SET maintenance_work_mem = '512MB'")
                cur.execute(INDEXES)
                pg.commit()
            for feed in FEEDS:
                cur.execute(f"DROP TABLE IF EXISTS {_staging(feed)}")
            cur.execute("ANALYZE " + ", ".join(TABLES))
            pg.commit()
        log(f"done in {time.time() - started:.0f}s")
        return applied
    finally:
        pg.close()  # also releases the advisory lock


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--database-url", default=os.getenv("NYC_DATABASE_URL", ""),
                    help="Owner connection, e.g. postgresql://user@/nyc?host=/tmp")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--replace", action="store_true", help="Full load: drop and rebuild the NYC tables")
    mode.add_argument("--refresh", action="store_true", help="Incremental: only rows changed since the last sync")
    ap.add_argument("--since", type=date.fromisoformat, default=DEFAULT_SINCE, help="First day to load (full load)")
    ap.add_argument("--workers", type=int, default=6, help="Parallel downloads")
    args = ap.parse_args()
    if not args.database_url:
        sys.exit("--database-url (or NYC_DATABASE_URL) is required")
    try:
        sync(args.database_url, replace=args.replace, since=args.since, workers=args.workers,
             log=lambda m: print(m, flush=True))
    except FeedError as exc:
        sys.exit(f"sync failed: {exc}")


if __name__ == "__main__":
    main()
