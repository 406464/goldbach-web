CREATE TABLE mart.event_days (
    environment text NOT NULL,
    day date NOT NULL,
    status text NOT NULL,
    snapshot_at timestamptz NOT NULL,
    PRIMARY KEY (environment, day)
);
CREATE TABLE mart.traffic_counts (
    environment text NOT NULL,
    day date NOT NULL,
    event_type text NOT NULL,
    source text,
    referrer_content_id text,
    partner_id text,
    placement_id text,
    destination_id text,
    referrer_domain text,
    webview text,
    landing_id text,
    campaign text,
    event_count bigint NOT NULL,
    FOREIGN KEY (environment, day) REFERENCES mart.event_days ON DELETE CASCADE
);
CREATE INDEX ON mart.traffic_counts (environment, day);

-- Schedule CALL mart.maintain_events() hourly as analytics_rollup (autocommit).
-- The default run also closes stale partial days and fills gaps after the last rollup.
-- After correcting coverage, pass 8..30 to rebuild more retained Shanghai days,
-- still including today. Nothing is scheduled here.
CREATE PROCEDURE mart.maintain_events(refresh_days integer DEFAULT 7)
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
DECLARE
    snapshot timestamptz;
    today date;
    first_day date;
    retain_from date;
    raw_from timestamptz;
    refreshed_days mart.event_days[];
BEGIN
    IF refresh_days IS NULL OR refresh_days NOT BETWEEN 7 AND 30 THEN
        RAISE EXCEPTION 'refresh_days must be between 7 and 30';
    END IF;
    PERFORM pg_advisory_xact_lock(74816923, 1);
    snapshot := clock_timestamp();
    today := (snapshot AT TIME ZONE 'Asia/Shanghai')::date;
    first_day := today - (refresh_days - 1);
    retain_from := (today - interval '13 months')::date;
    raw_from := snapshot - interval '720 hours';

    -- Select the per-environment gaps and stale partials before replacing any rows.
    WITH candidates AS (
        SELECT env.environment, start.calendar_from + offset_day.n AS day
        FROM (VALUES ('prod'), ('staging')) AS env(environment)
        CROSS JOIN LATERAL (
            SELECT greatest(retain_from, least(first_day, coalesce(max(d.day) + 1, first_day))) AS calendar_from
            FROM mart.event_days AS d WHERE d.environment = env.environment
        ) AS start
        CROSS JOIN generate_series(0, today - start.calendar_from) AS offset_day(n)
        UNION ALL
        SELECT d.environment, d.day FROM mart.event_days AS d
        WHERE d.day >= retain_from AND d.day < first_day AND d.status = 'partial'
    )
    SELECT array_agg(ROW(d.environment, d.day,
           CASE WHEN d.day = today THEN 'partial'
                WHEN bounds.day_start < raw_from THEN 'missing'
                WHEN c.status IS NOT NULL THEN CASE WHEN c.status = 'complete' THEN 'complete' ELSE 'missing' END
                WHEN (SELECT count(DISTINCT s.slot_start) FROM raw.event_coverage_slots AS s
                      WHERE s.environment = d.environment
                        AND s.slot_start >= bounds.day_start
                        AND s.slot_start < ((d.day + 1)::timestamp AT TIME ZONE 'Asia/Shanghai')) = 1440 THEN 'complete'
                ELSE 'missing' END,
           snapshot)::mart.event_days)
    INTO refreshed_days
    FROM candidates AS d
    CROSS JOIN LATERAL (SELECT d.day::timestamp AT TIME ZONE 'Asia/Shanghai' AS day_start) AS bounds
    LEFT JOIN raw.event_coverage AS c ON c.environment = d.environment AND c.day = d.day;

    DELETE FROM mart.event_days WHERE day < retain_from;
    DELETE FROM mart.event_days AS d USING unnest(refreshed_days) AS r
    WHERE d.environment = r.environment AND d.day = r.day;
    INSERT INTO mart.event_days SELECT * FROM unnest(refreshed_days);

    INSERT INTO mart.traffic_counts
    SELECT e.environment, d.day, e.event_type,
           CASE WHEN e.event_type = 'page_view' THEN
               CASE WHEN e.webview = 'zhihu_app' THEN 'zhihu_app'
                    WHEN e.referrer_domain IN ('zhihu.com', 'www.zhihu.com', 'zhuanlan.zhihu.com') THEN 'zhihu_web'
                    WHEN e.webview IN ('wechat', 'wechat_app') THEN 'wechat'
                    ELSE 'other' END
           END AS source,
           CASE WHEN e.event_type = 'page_view' THEN e.referrer_content_id END AS referrer_content_id,
           CASE WHEN e.event_type = 'outbound_click' THEN e.partner_id END AS partner_id,
           CASE WHEN e.event_type = 'outbound_click' THEN e.placement_id END AS placement_id,
           CASE WHEN e.event_type = 'outbound_click' THEN e.destination_id END AS destination_id,
           e.referrer_domain, e.webview, e.landing_id, e.campaign,
           count(*)
    FROM raw.events AS e
    JOIN unnest(refreshed_days) AS d ON d.environment = e.environment
      AND e.received_at >= (d.day::timestamp AT TIME ZONE 'Asia/Shanghai')
      AND e.received_at < ((d.day + 1)::timestamp AT TIME ZONE 'Asia/Shanghai')
    WHERE e.received_at < snapshot AND d.status <> 'missing'
    GROUP BY e.environment, d.day, e.event_type, 4, 5, 6, 7, 8, 9, 10, 11, 12;

    DELETE FROM raw.events WHERE received_at < raw_from;
    DELETE FROM raw.event_coverage_slots WHERE slot_start < raw_from;
    DELETE FROM raw.event_coverage WHERE day < retain_from;
END;
$$;
REVOKE ALL ON PROCEDURE mart.maintain_events(integer) FROM PUBLIC;
GRANT USAGE ON SCHEMA mart TO analytics_rollup, grafana_ro, grafana_ro_staging;
GRANT SELECT, INSERT, DELETE ON mart.event_days, mart.traffic_counts TO analytics_rollup;
GRANT EXECUTE ON PROCEDURE mart.maintain_events(integer) TO analytics_rollup;

CREATE VIEW mart.event_day_totals AS
SELECT d.environment, d.day, d.day::timestamp AT TIME ZONE 'Asia/Shanghai' AS day_start,
       d.status, d.snapshot_at, 'web-analytics-v3.phase1'::text AS metric_version,
       coalesce(sum(t.event_count) FILTER (WHERE t.event_type = 'page_view'), CASE WHEN d.status = 'complete' THEN 0 END)::bigint AS page_views,
       coalesce(sum(t.event_count) FILTER (WHERE t.event_type = 'outbound_click'), CASE WHEN d.status = 'complete' THEN 0 END)::bigint AS outbound_clicks,
       coalesce(sum(t.event_count) FILTER (WHERE t.event_type = 'clipboard_success'), CASE WHEN d.status = 'complete' THEN 0 END)::bigint AS clipboard_successes
FROM mart.event_days AS d
LEFT JOIN mart.traffic_counts AS t USING (environment, day)
GROUP BY d.environment, d.day;

CREATE VIEW mart.traffic_daily AS
SELECT t.*, d.status, d.snapshot_at, d.day::timestamp AT TIME ZONE 'Asia/Shanghai' AS day_start
FROM mart.traffic_counts AS t JOIN mart.event_days AS d USING (environment, day);

CREATE VIEW mart.prod_event_days WITH (security_barrier = true) AS
SELECT * FROM mart.event_day_totals WHERE environment = 'prod';
CREATE VIEW mart.prod_traffic_daily WITH (security_barrier = true) AS
SELECT * FROM mart.traffic_daily WHERE environment = 'prod';
CREATE VIEW mart.staging_event_days WITH (security_barrier = true) AS
SELECT * FROM mart.event_day_totals WHERE environment = 'staging';
CREATE VIEW mart.staging_traffic_daily WITH (security_barrier = true) AS
SELECT * FROM mart.traffic_daily WHERE environment = 'staging';
GRANT SELECT ON mart.prod_event_days, mart.prod_traffic_daily TO grafana_ro;
GRANT SELECT ON mart.staging_event_days, mart.staging_traffic_daily TO grafana_ro_staging;

CREATE VIEW research.event_days WITH (security_barrier = true) AS
SELECT day, status, page_views, outbound_clicks, clipboard_successes, metric_version, snapshot_at
FROM mart.prod_event_days;
GRANT USAGE ON SCHEMA research TO research_ro;
GRANT SELECT ON research.event_days TO research_ro;
