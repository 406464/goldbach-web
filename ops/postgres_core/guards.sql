-- Historical rows are loaded first. New leases and submissions always use the current task generation.
CREATE FUNCTION guard_formal_lease() RETURNS trigger LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF (OLD.desk,OLD.gap,OLD.task_rev,OLD.statement_sha256)
           IS DISTINCT FROM (NEW.desk,NEW.gap,NEW.task_rev,NEW.statement_sha256) THEN
            RAISE EXCEPTION 'formal lease binding is immutable' USING ERRCODE='23514';
        END IF;
        IF OLD.submitted_at IS NOT NULL OR NOT (
            NEW.submitted_at IS NOT NULL OR (OLD.pr IS NULL AND NEW.pr IS NOT NULL)
            OR (OLD.head IS NULL AND NEW.head IS NOT NULL)
            OR (OLD.direct_submission=0 AND NEW.direct_submission<>0)) THEN
            RETURN NEW;
        END IF;
        IF OLD.released_at IS NOT NULL OR OLD.finished_at IS NOT NULL THEN
            RAISE EXCEPTION 'inactive formal lease' USING ERRCODE='23514';
        END IF;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM lifecycle_tasks t JOIN goldbach_task_openings o ON o.desk=t.desk AND o.gap=t.id
        WHERE t.desk=NEW.desk AND t.id=NEW.gap AND t.status='open' AND t.closing_event IS NULL
          AND t.task_rev=NEW.task_rev AND t.statement_sha256=NEW.statement_sha256 AND t.statement_sha256<>''
          AND (NOT EXISTS (SELECT 1 FROM cut_tasks c WHERE c.desk=t.desk AND c.id=t.id)
               OR EXISTS (SELECT 1 FROM cut_premises p JOIN desk_reductions r USING(desk,run)
                          WHERE p.desk=t.desk AND p.child=t.id AND r.state='live'))
    ) THEN
        RAISE EXCEPTION 'stale or unbound formal lease' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER guard_formal_claim BEFORE INSERT ON goldbach_leases FOR EACH ROW EXECUTE FUNCTION guard_formal_lease();
CREATE TRIGGER guard_formal_submit BEFORE UPDATE OF submitted_at,pr,head,direct_submission,desk,gap,task_rev,statement_sha256
    ON goldbach_leases FOR EACH ROW EXECUTE FUNCTION guard_formal_lease();
