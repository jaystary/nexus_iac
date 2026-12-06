{# Synced with vendored ledger/privacy-policy.vendor.yaml (privacy-policy/v2, strict ASCII column enforcement). #}
{% macro privacy_query() %}
select table_name, column_name
from information_schema.columns
where table_schema = {{ literal(ref('kosten_ereignis').schema) }}
    and table_name in ('cur_zeilen', 'model_aufrufe', 'model_zuordnung', 'kosten_ereignis',
        'kosten_task_tag', 'kosten_stream_tag', 'abgleich_tag', 'stream_bezug', 'kosten_bezug_tag',
        'model_refused_bezug_tag')
    and lower(column_name) not in ('personalaufwand', 'personalbewegung', 'personalkosten_cent', 'personentage')
    and (
        lower(column_name) like '%subject%'
        or lower(column_name) like '%owner%'
        or lower(column_name) like '%person%'
        or lower(column_name) like '%principal%'
        or lower(column_name) like '%email%'
        or lower(column_name) like '%user%'
        or lower(column_name) like '%agent%'
        or lower(column_name) like '%session%'
        or lower(column_name) like '%sandbox%'
        or lower(column_name) like '%mitarbeiter%'
        or lower(column_name) like '%employee%'
        or lower(column_name) like '%benutzer%'
        or lower(column_name) like '%reviewer%'
        or lower(column_name) like '%approver%'
        or lower(column_name) like '%assignee%'
        or lower(column_name) like '%signer%'
        or lower(column_name) like '%vorname%'
        or lower(column_name) like '%nachname%'
        or lower(column_name) like '%contributor%'
        or lower(column_name) like '%dwell%'
        or lower(column_name) like '%verweildauer%'
        or lower(column_name) like '%handle_time%'
        or lower(column_name) like '%bearbeitungszeit%'
        or lower(column_name) like '%reaktionszeit%'
        or lower(column_name) like '%processing_speed%'
        or lower(column_name) like '%leistungsbewertung%'
        or lower(column_name) like '%rangliste%'
        or lower(column_name) like '%bewertung%'
        or lower(column_name) like '%krankenstand%'
        or lower(column_name) like '%fehlzeiten%'
        or lower(column_name) like '%kirchensteuer%'
        or lower(column_name) like '%schwerbehinderung%'
        or lower(column_name) like '%krankmeldung%'
        or lower(column_name) in (
            'sub', 'account', 'account_id', 'accountid', 'requestedby', 'requested_by', 'approvedby', 'approved_by',
            'createdby', 'created_by', 'lastmodifiedby', 'last_modified_by',
            'mail', 'author', 'committer', 'bearbeiter', 'firstname', 'first_name', 'lastname', 'last_name',
            'fullname', 'full_name', 'requester', 'requesteraccount', 'requester_account', 'actor', 'actorid',
            'actor_id', 'personalnummer', 'sozialversicherung', 'iban',
            'speed', 'velocity', 'response_time_ms', 'score', 'performance_score', 'ranking', 'rating',
            't_tx_ms', 't_admit_ms', 'timestamp_ms', 'epoch', 'state_epoch', 'intra_day_index', 'tlog_leaf_index',
            'gesund_gemeldet', 'eau_bereit', 'personalantrag', 'abwesenheit', 'onboarding', 'offboarding',
            'arbeitsvertrag', 'personal'
        )
        {% if target.type == 'duckdb' %}
        or regexp_matches(column_name, '[^ -~]')
        {% else %}
        or regexp_like(column_name, '[^ -~]')
        {% endif %}
    )
{% endmacro %}

{% macro person_columns_query() %}
{# Skip quoted identifiers and literals when looking for a field boundary. #}
{% set person_field = "^(?:[^\"']|\"(?:\"\"|[^\"])*\"|'(?:''|[^'])*')*[,(]\\s*(?:person|\"person\")\\s+" %}
select table_name, column_name
from information_schema.columns
where lower(table_catalog) = lower({{ literal(target.database) }})
    and lower(table_schema) = lower({{ literal(target.schema) }})
    and lower(column_name) not in ('personalaufwand', 'personalbewegung', 'personalkosten_cent', 'personentage')
    and (
        lower(column_name) like '%subject%'
        or lower(column_name) like '%owner%'
        or lower(column_name) like '%person%'
        or lower(column_name) like '%principal%'
        or lower(column_name) like '%email%'
        or lower(column_name) like '%user%'
        or (lower(column_name) like '%agent%' and lower(table_name) <> 'cur_rows')
        or lower(column_name) like '%session%'
        or lower(column_name) like '%sandbox%'
        or lower(column_name) like '%mitarbeiter%'
        or lower(column_name) like '%employee%'
        or lower(column_name) like '%benutzer%'
        or lower(column_name) like '%reviewer%'
        or lower(column_name) like '%approver%'
        or lower(column_name) like '%assignee%'
        or lower(column_name) like '%signer%'
        or lower(column_name) like '%vorname%'
        or lower(column_name) like '%nachname%'
        or lower(column_name) like '%contributor%'
        or lower(column_name) like '%dwell%'
        or lower(column_name) like '%verweildauer%'
        or lower(column_name) like '%handle_time%'
        or lower(column_name) like '%bearbeitungszeit%'
        or lower(column_name) like '%reaktionszeit%'
        or lower(column_name) like '%processing_speed%'
        or lower(column_name) like '%leistungsbewertung%'
        or lower(column_name) like '%rangliste%'
        or lower(column_name) like '%bewertung%'
        or lower(column_name) like '%krankenstand%'
        or lower(column_name) like '%fehlzeiten%'
        or lower(column_name) like '%kirchensteuer%'
        or lower(column_name) like '%schwerbehinderung%'
        or lower(column_name) like '%krankmeldung%'
        or lower(column_name) in (
            'sub', 'account', 'account_id', 'accountid', 'requestedby', 'requested_by', 'approvedby', 'approved_by',
            'createdby', 'created_by', 'lastmodifiedby', 'last_modified_by',
            'mail', 'author', 'committer', 'bearbeiter', 'firstname', 'first_name', 'lastname', 'last_name',
            'fullname', 'full_name', 'requester', 'requesteraccount', 'requester_account', 'actor', 'actorid',
            'actor_id', 'personalnummer', 'sozialversicherung', 'iban',
            'speed', 'velocity', 'response_time_ms', 'score', 'performance_score', 'ranking', 'rating',
            't_tx_ms', 't_admit_ms', 'timestamp_ms', 'epoch', 'state_epoch', 'intra_day_index', 'tlog_leaf_index',
            'gesund_gemeldet', 'eau_bereit', 'personalantrag', 'abwesenheit', 'onboarding', 'offboarding',
            'arbeitsvertrag', 'personal'
        )
        {% if target.type == 'duckdb' %}
        or regexp_matches(column_name, '[^ -~]')
        or regexp_matches(lower(data_type), {{ literal(person_field) }})
        {% else %}
        or regexp_like(column_name, '[^ -~]')
        or regexp_like(lower(data_type), {{ literal(person_field) }})
        {% endif %}
        or (
            -- An unstructured Bezug can hide a person from the catalog.
            lower(column_name) like '%bezug%'
            and lower(data_type) not like '{{ "struct" if target.type == "duckdb" else "row" }}(%)'
        )
    )
{% endmacro %}
