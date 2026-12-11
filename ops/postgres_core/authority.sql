CREATE TABLE core_authority (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    writable boolean NOT NULL,
    generation bigint NOT NULL
);
INSERT INTO core_authority VALUES (true,true,0);

CREATE FUNCTION core_writer_fence() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path FROM CURRENT AS $$
BEGIN
    UPDATE core_authority SET generation=generation+1 WHERE singleton AND writable;
    IF NOT FOUND THEN RAISE EXCEPTION 'retired core writer' USING ERRCODE='25006'; END IF;
    RETURN NULL;
END $$;
