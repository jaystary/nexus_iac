-- Rights of the Factory API on the Event Log (Spec 51 E14.23); the Job event-log-schema runs this as context_owner after
-- workflow_events.sql, in one transaction. Nothing else: no other table, no UPDATE, no DELETE. The writer also writes
-- kontext.geaendert of an Abwahl to pilot.object_events and the restore reads it there (Spec 46 section 3.3, E22.22).
GRANT CONNECT ON DATABASE factory_pilot_context TO factory_api_leser, factory_api_schreiber;
GRANT USAGE ON SCHEMA pilot TO factory_api_leser, factory_api_schreiber;
REVOKE ALL ON pilot.workflow_events, pilot.object_events FROM PUBLIC;
GRANT SELECT ON pilot.workflow_events TO factory_api_leser;
GRANT SELECT, INSERT ON pilot.workflow_events TO factory_api_schreiber;
GRANT SELECT, INSERT ON pilot.object_events TO factory_api_schreiber;
