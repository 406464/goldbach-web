CREATE FUNCTION json_extract(doc text, path text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
AS $$ SELECT doc::jsonb #>> string_to_array(substr(path,3),'.') $$;

CREATE FUNCTION core_json_bytea(doc bytea, path text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
AS $$ SELECT convert_from(doc,'UTF8')::jsonb #>> string_to_array(substr(path,3),'.') $$;

CREATE FUNCTION json_type(doc text, path text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
    SELECT CASE jsonb_typeof(val) WHEN 'number' THEN CASE WHEN val::text ~ '^-?[0-9]+$' THEN 'integer' ELSE 'real' END
           WHEN 'boolean' THEN val::text WHEN 'string' THEN 'text' ELSE jsonb_typeof(val) END
    FROM (SELECT doc::jsonb #> string_to_array(substr(path,3),'.') AS val) s
$$;

CREATE FUNCTION unixepoch() RETURNS bigint LANGUAGE sql STABLE AS $$
    SELECT floor(extract(epoch FROM statement_timestamp()))::bigint
$$;

CREATE FUNCTION core_count_true(bigint, boolean) RETURNS bigint LANGUAGE sql IMMUTABLE STRICT
AS $$ SELECT $1 + $2::int $$;
CREATE AGGREGATE sum(boolean) (sfunc=core_count_true, stype=bigint, initcond='0');
CREATE FUNCTION json_remove(doc text,path text) RETURNS text LANGUAGE sql IMMUTABLE STRICT
AS $$ SELECT (doc::jsonb #- string_to_array(substr(path,3),'.'))::text $$;
CREATE FUNCTION json_set(doc text,path text,val text) RETURNS text LANGUAGE sql IMMUTABLE
AS $$ SELECT jsonb_set(doc::jsonb,string_to_array(substr(path,3),'.'),coalesce(to_jsonb(val),'null'::jsonb))::text $$;
CREATE FUNCTION json_set(doc text,p1 text,v1 text,p2 text,v2 bigint) RETURNS text LANGUAGE sql IMMUTABLE
AS $$ SELECT jsonb_set(jsonb_set(doc::jsonb,string_to_array(substr(p1,3),'.'),to_jsonb(v1)),
                       string_to_array(substr(p2,3),'.'),to_jsonb(v2))::text $$;
