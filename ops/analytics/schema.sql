-- One-time bootstrap in a dedicated analytics database, as a migration owner.
-- Grant each NOLOGIN group to its own service login; do not combine them.
CREATE ROLE ingestor NOLOGIN;
CREATE ROLE ingestor_staging NOLOGIN;
CREATE ROLE analytics_coverage NOLOGIN;
CREATE ROLE analytics_rollup NOLOGIN;
CREATE ROLE grafana_ro NOLOGIN;
CREATE ROLE grafana_ro_staging NOLOGIN;
CREATE ROLE research_ro NOLOGIN;

CREATE SCHEMA raw;
CREATE SCHEMA mart;
CREATE SCHEMA research;
REVOKE ALL ON SCHEMA raw, mart, research FROM PUBLIC;

CREATE TABLE raw.events (
    environment text NOT NULL CHECK (environment IN ('prod', 'staging')),
    client_event_id uuid NOT NULL,
    event_type text NOT NULL CHECK (event_type IN ('page_view', 'outbound_click', 'clipboard_success')),
    received_at timestamptz NOT NULL DEFAULT now(),
    partner_id text,
    placement_id text,
    destination_id text,
    referrer_domain text,
    referrer_content_id text,
    webview text,
    landing_id text,
    campaign text,
    UNIQUE (environment, client_event_id)
);
CREATE INDEX ON raw.events (received_at);
ALTER TABLE raw.events ENABLE ROW LEVEL SECURITY;
CREATE POLICY prod_ingest ON raw.events FOR INSERT TO ingestor WITH CHECK (environment = 'prod');
CREATE POLICY staging_ingest ON raw.events FOR INSERT TO ingestor_staging WITH CHECK (environment = 'staging');
CREATE POLICY rollup_read ON raw.events FOR SELECT TO analytics_rollup USING (true);
CREATE POLICY rollup_delete ON raw.events FOR DELETE TO analytics_rollup
    USING (received_at < statement_timestamp() - interval '720 hours');
GRANT USAGE ON SCHEMA raw TO ingestor, ingestor_staging, analytics_coverage, analytics_rollup;
GRANT INSERT ON raw.events TO ingestor, ingestor_staging;
GRANT SELECT, DELETE ON raw.events TO analytics_rollup;

-- Ops writes one marker per environment and Shanghai calendar day. Example:
-- INSERT INTO raw.event_coverage (environment, day, status) VALUES ($1, $2, $3)
-- ON CONFLICT (environment, day) DO UPDATE SET status = EXCLUDED.status;
-- Use partial for verified incomplete coverage (including an open day); missing for
-- an unverified or absent source. Only mark an ended day complete after checking
-- full-day collector uptime, queue drain, drops and sink health independently.
CREATE TABLE raw.event_coverage (
    environment text NOT NULL CHECK (environment IN ('prod', 'staging')),
    day date NOT NULL,
    status text NOT NULL CHECK (status IN ('missing', 'partial', 'complete')),
    PRIMARY KEY (environment, day),
    CHECK (day <= (statement_timestamp() AT TIME ZONE 'Asia/Shanghai')::date),
    CHECK (status <> 'complete' OR day < (statement_timestamp() AT TIME ZONE 'Asia/Shanghai')::date)
);
GRANT INSERT, SELECT, UPDATE (status) ON raw.event_coverage TO analytics_coverage;
GRANT SELECT ON raw.event_coverage TO analytics_rollup;
CREATE POLICY rollup_expired_coverage ON raw.event_coverage FOR DELETE TO analytics_rollup
    USING (day < ((statement_timestamp() AT TIME ZONE 'Asia/Shanghai')::date - interval '13 months')::date);
ALTER TABLE raw.event_coverage ENABLE ROW LEVEL SECURITY;
CREATE POLICY coverage_writer ON raw.event_coverage TO analytics_coverage USING (true) WITH CHECK (true);
CREATE POLICY coverage_read ON raw.event_coverage FOR SELECT TO analytics_rollup USING (true);
GRANT DELETE ON raw.event_coverage TO analytics_rollup;

CREATE TABLE raw.event_coverage_slots (
    environment text NOT NULL CHECK (environment IN ('prod', 'staging')),
    slot_start timestamptz NOT NULL,
    generation uuid NOT NULL,
    PRIMARY KEY (environment, slot_start, generation),
    CHECK (mod(extract(epoch FROM slot_start), 60) = 0),
    CHECK (slot_start + interval '1 minute' <= statement_timestamp())
);
CREATE INDEX ON raw.event_coverage_slots (slot_start);
ALTER TABLE raw.event_coverage_slots ENABLE ROW LEVEL SECURITY;
CREATE POLICY prod_slot_ingest ON raw.event_coverage_slots FOR INSERT TO ingestor WITH CHECK (environment = 'prod');
CREATE POLICY staging_slot_ingest ON raw.event_coverage_slots FOR INSERT TO ingestor_staging WITH CHECK (environment = 'staging');
CREATE POLICY rollup_slot_read ON raw.event_coverage_slots FOR SELECT TO analytics_rollup USING (true);
CREATE POLICY rollup_slot_delete ON raw.event_coverage_slots FOR DELETE TO analytics_rollup
    USING (slot_start < statement_timestamp() - interval '720 hours');
GRANT INSERT ON raw.event_coverage_slots TO ingestor, ingestor_staging;
GRANT SELECT, DELETE ON raw.event_coverage_slots TO analytics_rollup;
