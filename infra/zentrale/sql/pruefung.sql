-- Read-only check of the Event Log rights (Spec 51 E14.23, runbook step 2): every row must be t.
SELECT has_table_privilege('factory_api_leser', 'pilot.workflow_events', 'SELECT');
SELECT NOT has_table_privilege('factory_api_leser', 'pilot.workflow_events', 'INSERT, UPDATE, DELETE, TRUNCATE');
SELECT has_table_privilege('factory_api_schreiber', 'pilot.workflow_events', 'SELECT');
SELECT has_table_privilege('factory_api_schreiber', 'pilot.workflow_events', 'INSERT');
SELECT NOT has_table_privilege('factory_api_schreiber', 'pilot.workflow_events', 'UPDATE, DELETE, TRUNCATE');
SELECT has_table_privilege('factory_api_schreiber', 'pilot.object_events', 'SELECT');
SELECT has_table_privilege('factory_api_schreiber', 'pilot.object_events', 'INSERT');
SELECT NOT has_table_privilege('factory_api_schreiber', 'pilot.object_events', 'UPDATE, DELETE, TRUNCATE');
SELECT NOT has_table_privilege('factory_api_leser', 'pilot.object_events', 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER');
SELECT NOT has_table_privilege(r, t, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')
  FROM unnest(ARRAY['factory_api_leser', 'factory_api_schreiber']) AS r,
       unnest(ARRAY['pilot.context_events', 'pilot.source_references']) AS t;
