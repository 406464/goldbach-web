\set ON_ERROR_STOP on
-- Disposable empty database only. Bootstrap and fixtures are rolled back.
BEGIN;
\ir schema.sql
\ir rollup.sql
SET LOCAL TIME ZONE 'UTC';
SELECT set_config('analytics.test_day', ((statement_timestamp() AT TIME ZONE 'Asia/Shanghai')::date - 3)::text, true);

SET ROLE ingestor;
INSERT INTO raw.event_coverage_slots (environment, slot_start, generation)
SELECT 'prod', (current_setting('analytics.test_day')::date + fixture.day_offset)::timestamp
               AT TIME ZONE 'Asia/Shanghai' + n * interval '1 minute', fixture.generation::uuid
FROM (VALUES (1, '00000000-0000-0000-0000-000000000011'),
             (-1, '00000000-0000-0000-0000-000000000012'),
             (-1, '00000000-0000-0000-0000-000000000013')) AS fixture(day_offset, generation)
CROSS JOIN generate_series(0, 1439) AS minute(n)
WHERE fixture.day_offset = 1 OR n <> 600;
INSERT INTO raw.event_coverage_slots VALUES
  ('prod', (current_setting('analytics.test_day')::date - 31)::timestamp AT TIME ZONE 'Asia/Shanghai',
   '00000000-0000-0000-0000-000000000011');
DO $$ BEGIN
  BEGIN
    INSERT INTO raw.event_coverage_slots VALUES ('staging', date_trunc('minute', now()) - interval '1 minute', gen_random_uuid());
    RAISE EXCEPTION 'prod writer accepted staging coverage';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
  BEGIN
    INSERT INTO raw.event_coverage_slots VALUES ('prod', date_trunc('minute', statement_timestamp()), gen_random_uuid());
    RAISE EXCEPTION 'writer sealed an open slot';
  EXCEPTION WHEN check_violation THEN NULL; END;
  IF has_table_privilege(current_user, 'raw.event_coverage_slots', 'SELECT,UPDATE,DELETE')
     OR has_table_privilege(current_user, 'raw.event_coverage', 'INSERT,UPDATE') THEN
    RAISE EXCEPTION 'ingestor has excess privileges';
  END IF;
END $$;
INSERT INTO raw.events (environment, client_event_id, event_type, received_at, referrer_domain, webview) VALUES
  ('prod', '00000000-0000-0000-0000-000000000001', 'page_view', current_setting('analytics.test_day')::date::timestamp AT TIME ZONE 'Asia/Shanghai', 'zhihu.com', 'zhihu_app'),
  ('prod', '00000000-0000-0000-0000-000000000001', 'page_view', current_setting('analytics.test_day')::date::timestamp AT TIME ZONE 'Asia/Shanghai', 'zhihu.com', 'zhihu_app'),
  ('prod', '00000000-0000-0000-0000-000000000002', 'page_view', (current_setting('analytics.test_day')::date::timestamp AT TIME ZONE 'Asia/Shanghai') - interval '1 second', 'zhuanlan.zhihu.com', NULL),
  ('prod', '00000000-0000-0000-0000-000000000003', 'clipboard_success', (current_setting('analytics.test_day')::date - 31)::timestamp AT TIME ZONE 'Asia/Shanghai', NULL, NULL)
ON CONFLICT DO NOTHING;
DO $$ BEGIN
  BEGIN
    INSERT INTO raw.events (environment, client_event_id, event_type) VALUES ('staging', '00000000-0000-0000-0000-000000000001', 'page_view') ON CONFLICT DO NOTHING;
    RAISE EXCEPTION 'prod writer accepted staging';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END $$;
RESET ROLE;
SET ROLE ingestor_staging;
INSERT INTO raw.event_coverage_slots VALUES
  ('staging', (current_setting('analytics.test_day')::date + 1)::timestamp AT TIME ZONE 'Asia/Shanghai',
   '00000000-0000-0000-0000-000000000014') ON CONFLICT DO NOTHING;
DO $$ BEGIN
  BEGIN
    INSERT INTO raw.event_coverage_slots VALUES ('prod', date_trunc('minute', now()) - interval '1 minute', gen_random_uuid());
    RAISE EXCEPTION 'staging writer accepted prod coverage';
  EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END $$;
INSERT INTO raw.events (environment, client_event_id, event_type, received_at, partner_id, placement_id, destination_id)
VALUES ('staging', '00000000-0000-0000-0000-000000000001', 'outbound_click', current_setting('analytics.test_day')::date::timestamp AT TIME ZONE 'Asia/Shanghai', 'zhihu', 'untagged', 'zhihu_other') ON CONFLICT DO NOTHING;
RESET ROLE;

SET ROLE analytics_coverage;
INSERT INTO raw.event_coverage (environment, day, status) VALUES
  ('prod', current_setting('analytics.test_day')::date, 'complete'),
  ('prod', current_setting('analytics.test_day')::date + 2, 'partial'),
  ('staging', current_setting('analytics.test_day')::date, 'complete');
DO $$ BEGIN
  BEGIN
    INSERT INTO raw.event_coverage (environment, day, status) VALUES ('prod', (statement_timestamp() AT TIME ZONE 'Asia/Shanghai')::date, 'complete');
    RAISE EXCEPTION 'accepted complete for an open day';
  EXCEPTION WHEN check_violation THEN NULL; END;
END $$;
INSERT INTO raw.event_coverage (environment, day, status)
VALUES ('prod', current_setting('analytics.test_day')::date + 3, 'missing');
RESET ROLE;

SET ROLE analytics_rollup;
CALL mart.maintain_events();
RESET ROLE;
SET ROLE grafana_ro;
DO $$
DECLARE d date := current_setting('analytics.test_day')::date;
BEGIN
  IF (SELECT count(*) FROM mart.prod_event_days) <> 7 THEN RAISE EXCEPTION 'expected seven continuous Shanghai dates'; END IF;
  IF NOT EXISTS (SELECT FROM mart.prod_event_days WHERE day = d-1 AND status = 'missing' AND page_views IS NULL) THEN RAISE EXCEPTION 'traffic without full coverage cannot produce official counts'; END IF;
  IF NOT EXISTS (SELECT FROM mart.prod_event_days WHERE day = d-2 AND status = 'missing' AND page_views IS NULL) THEN RAISE EXCEPTION 'unmarked empty day must remain missing'; END IF;
  IF NOT EXISTS (SELECT FROM mart.prod_event_days WHERE day = d AND status = 'complete' AND page_views = 1 AND outbound_clicks = 0) THEN RAISE EXCEPTION 'Shanghai midnight or deduplication is wrong'; END IF;
  IF NOT EXISTS (SELECT FROM mart.prod_event_days WHERE day = d+1 AND status = 'complete' AND page_views = 0 AND outbound_clicks = 0 AND clipboard_successes = 0) THEN RAISE EXCEPTION 'complete empty day must produce zeroes'; END IF;
  IF NOT EXISTS (SELECT FROM mart.prod_event_days WHERE day = d+2 AND status = 'missing' AND page_views IS NULL) THEN RAISE EXCEPTION 'an incomplete historical day must remain missing'; END IF;
  IF NOT EXISTS (SELECT FROM mart.prod_event_days
                 WHERE day = (snapshot_at AT TIME ZONE 'Asia/Shanghai')::date
                   AND status = 'partial' AND page_views IS NULL) THEN RAISE EXCEPTION 'an empty open day must remain partial'; END IF;
  IF NOT EXISTS (SELECT FROM mart.prod_traffic_daily WHERE day = d AND source = 'zhihu_app' AND event_count = 1) THEN RAISE EXCEPTION 'Zhihu App classification is wrong'; END IF;
  IF has_schema_privilege(current_user, 'raw', 'USAGE') OR has_table_privilege(current_user, 'mart.staging_event_days', 'SELECT') OR has_table_privilege(current_user, 'mart.event_days', 'SELECT') OR has_schema_privilege(current_user, 'research', 'USAGE') THEN RAISE EXCEPTION 'prod Grafana isolation failed'; END IF;
END $$;
RESET ROLE;
SET ROLE grafana_ro_staging;
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM mart.staging_traffic_daily WHERE partner_id = 'zhihu' AND placement_id = 'untagged' AND destination_id = 'zhihu_other' AND event_count = 1)
     OR NOT EXISTS (SELECT FROM mart.staging_event_days WHERE day = current_setting('analytics.test_day')::date + 1 AND status = 'missing')
     OR has_table_privilege(current_user, 'mart.prod_event_days', 'SELECT') THEN RAISE EXCEPTION 'staging isolation or outbound breakdown failed'; END IF;
END $$;
RESET ROLE;
SET ROLE research_ro;
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM research.event_days WHERE metric_version = 'web-analytics-v3.phase1' AND snapshot_at IS NOT NULL) OR has_schema_privilege(current_user, 'mart', 'USAGE') OR has_schema_privilege(current_user, 'raw', 'USAGE') THEN RAISE EXCEPTION 'research metadata or isolation failed'; END IF;
END $$;
RESET ROLE;

SET ROLE ingestor;
INSERT INTO raw.events (environment, client_event_id, event_type, received_at, referrer_domain) VALUES
 ('prod', '00000000-0000-0000-0000-000000000004', 'page_view', (current_setting('analytics.test_day')::date::timestamp AT TIME ZONE 'Asia/Shanghai') + interval '1 hour', 'zhihu.com')
ON CONFLICT DO NOTHING;
RESET ROLE;
SET ROLE analytics_rollup;
CALL mart.maintain_events();
CALL mart.maintain_events();
RESET ROLE;
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM mart.prod_event_days WHERE day = current_setting('analytics.test_day')::date AND page_views = 2)
     OR NOT EXISTS (SELECT FROM mart.prod_traffic_daily WHERE day = current_setting('analytics.test_day')::date AND source = 'zhihu_web' AND event_count = 1) THEN RAISE EXCEPTION 'late event did not replace daily rollup idempotently'; END IF;
  IF EXISTS (SELECT FROM raw.events WHERE client_event_id = '00000000-0000-0000-0000-000000000003')
     OR EXISTS (SELECT FROM raw.event_coverage_slots WHERE slot_start < now() - interval '720 hours') THEN RAISE EXCEPTION 'expired raw data was not removed'; END IF;
  IF NOT EXISTS (SELECT FROM raw.events WHERE client_event_id = '00000000-0000-0000-0000-000000000002') THEN
    RAISE EXCEPTION 'events from a missing day were discarded prematurely';
  END IF;
END $$;

INSERT INTO mart.event_days (environment, day, status, snapshot_at) VALUES
  ('prod', current_setting('analytics.test_day')::date - 60, 'complete', now()),
  ('prod', current_setting('analytics.test_day')::date - 500, 'complete', now());
SET ROLE analytics_coverage;
INSERT INTO raw.event_coverage (environment, day, status)
VALUES ('prod', current_setting('analytics.test_day')::date, 'missing')
ON CONFLICT (environment, day) DO UPDATE SET status = EXCLUDED.status;
RESET ROLE;
SET ROLE analytics_rollup;
CALL mart.maintain_events();
RESET ROLE;
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM mart.prod_event_days WHERE day = current_setting('analytics.test_day')::date AND status = 'missing' AND page_views IS NULL)
     OR EXISTS (SELECT FROM mart.prod_traffic_daily WHERE day = current_setting('analytics.test_day')::date) THEN RAISE EXCEPTION 'coverage correction did not retract stale values'; END IF;
  IF NOT EXISTS (SELECT FROM mart.prod_event_days WHERE day = current_setting('analytics.test_day')::date - 60 AND page_views = 0)
     OR EXISTS (SELECT FROM mart.prod_event_days WHERE day = current_setting('analytics.test_day')::date - 500) THEN RAISE EXCEPTION '13-month mart retention is wrong'; END IF;
END $$;

-- Simulate a stalled schedule with different last rollup dates per environment.
TRUNCATE mart.event_days, mart.traffic_counts;
SELECT set_config('analytics.test_today', (clock_timestamp() AT TIME ZONE 'Asia/Shanghai')::date::text, true);
INSERT INTO mart.event_days (environment, day, status, snapshot_at)
SELECT environment, current_setting('analytics.test_today')::date + day_offset, status, '2000-01-01 UTC'
FROM (VALUES ('prod', -32, 'complete'), ('prod', -15, 'complete'),
             ('prod', -14, 'missing'), ('prod', -13, 'partial'), ('prod', -12, 'partial'),
             ('staging', -33, 'partial')) AS fixture(environment, day_offset, status);
INSERT INTO mart.traffic_counts (environment, day, event_type, event_count)
SELECT environment, day, 'page_view', 9
FROM mart.event_days WHERE status <> 'missing';

SET ROLE analytics_coverage;
INSERT INTO raw.event_coverage (environment, day, status)
SELECT environment, current_setting('analytics.test_today')::date + day_offset, 'complete'
FROM (VALUES ('staging', -33), ('staging', -32), ('staging', -31), ('staging', -28),
             ('prod', -14), ('prod', -12)) AS fixture(environment, day_offset);
RESET ROLE;
SET ROLE ingestor;
INSERT INTO raw.event_coverage_slots (environment, slot_start, generation)
SELECT 'prod', ((current_setting('analytics.test_today')::date - 11)::timestamp
                AT TIME ZONE 'Asia/Shanghai') + n * interval '1 minute',
       '00000000-0000-0000-0000-000000000015'
FROM generate_series(0, 1439) AS minute(n);
INSERT INTO raw.events (environment, client_event_id, event_type, received_at)
SELECT 'prod', id::uuid, 'page_view',
       ((current_setting('analytics.test_today')::date + day_offset)::timestamp
        AT TIME ZONE 'Asia/Shanghai') + interval '23 hours 59 minutes 59 seconds'
FROM (VALUES (-12, '00000000-0000-0000-0000-000000000006'),
             (-11, '00000000-0000-0000-0000-000000000007')) AS fixture(day_offset, id);
RESET ROLE;
SET ROLE ingestor_staging;
INSERT INTO raw.events (environment, client_event_id, event_type, received_at)
VALUES ('staging', '00000000-0000-0000-0000-000000000005', 'page_view',
        ((current_setting('analytics.test_today')::date - 31)::timestamp
         AT TIME ZONE 'Asia/Shanghai') + interval '23 hours 59 minutes 59 seconds');
RESET ROLE;

SET ROLE analytics_rollup;
CALL mart.maintain_events();
CALL mart.maintain_events();
RESET ROLE;
DO $$
DECLARE d date := current_setting('analytics.test_today')::date;
BEGIN
  IF NOT EXISTS (SELECT FROM mart.prod_event_days WHERE day = d-12 AND status = 'complete' AND page_views = 1)
     OR NOT EXISTS (SELECT FROM mart.staging_event_days WHERE day = d-28 AND status = 'complete' AND page_views = 0) THEN
    RAISE EXCEPTION 'default recovery did not replace a retained historical partial';
  END IF;
  IF NOT EXISTS (SELECT FROM mart.prod_event_days WHERE day = d-11 AND status = 'complete' AND page_views = 1)
     OR NOT EXISTS (SELECT FROM mart.staging_event_days WHERE day = d-11 AND status = 'missing' AND page_views IS NULL)
     OR NOT EXISTS (SELECT FROM mart.prod_event_days WHERE day = d-13 AND status = 'missing' AND page_views IS NULL) THEN
    RAISE EXCEPTION 'default recovery did not use each environment''s coverage for the gap';
  END IF;
  IF NOT EXISTS (SELECT FROM mart.staging_event_days WHERE day = d-33 AND status = 'missing' AND page_views IS NULL)
     OR NOT EXISTS (SELECT FROM mart.staging_event_days WHERE day = d-32 AND status = 'missing' AND page_views IS NULL)
     OR NOT EXISTS (SELECT FROM mart.staging_event_days WHERE day = d-31 AND status = 'missing' AND page_views IS NULL)
     OR EXISTS (SELECT FROM mart.staging_traffic_daily WHERE day IN (d-33, d-32, d-31)) THEN
    RAISE EXCEPTION 'raw retention cutoff must make an unrecoverable partial or gap missing';
  END IF;
  IF NOT EXISTS (SELECT FROM mart.prod_event_days WHERE day = d-15 AND status = 'complete' AND page_views = 9 AND snapshot_at = '2000-01-01 UTC')
     OR NOT EXISTS (SELECT FROM mart.prod_event_days WHERE day = d-32 AND status = 'complete' AND page_views = 9 AND snapshot_at = '2000-01-01 UTC')
     OR NOT EXISTS (SELECT FROM mart.prod_event_days WHERE day = d-14 AND status = 'missing' AND snapshot_at = '2000-01-01 UTC') THEN
    RAISE EXCEPTION 'default recovery changed finalized historical data';
  END IF;
END $$;

SET ROLE analytics_rollup;
CALL mart.maintain_events(30);
RESET ROLE;
DO $$
DECLARE d date := current_setting('analytics.test_today')::date;
BEGIN
  IF NOT EXISTS (SELECT FROM mart.prod_event_days WHERE day = d-14 AND status = 'complete' AND page_views = 0)
     OR NOT EXISTS (SELECT FROM mart.prod_event_days WHERE day = d-15 AND status = 'missing')
     OR NOT EXISTS (SELECT FROM mart.staging_event_days WHERE day = d-31 AND status = 'missing')
     OR NOT EXISTS (SELECT FROM mart.prod_event_days
                    WHERE snapshot_at = (SELECT max(snapshot_at) FROM mart.prod_event_days)
                      AND day = (snapshot_at AT TIME ZONE 'Asia/Shanghai')::date
                      AND status = 'partial') THEN
    RAISE EXCEPTION 'manual 30-day rebuild did not refresh its requested window including today';
  END IF;
END $$;
ROLLBACK;
