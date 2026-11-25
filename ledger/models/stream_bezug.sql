-- The board item each Stream named per UTC hour, derived by publish.py from the declaration repository's first-parent
-- history (the workspace layer's SPEC.md 9.3) and passed as the variable stream_bezug: from valid_from, until valid_to.
{% set rows = var('stream_bezug') %}
{% if rows is string or rows is mapping or rows is not iterable %}
  {{ exceptions.raise_compiler_error('stream_bezug must be a list') }}
{% endif %}
{% set hour_re = '^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:00:00$' %}
{% for row in rows %}
  {% if row is not mapping or (row.keys() | list | sort) != ['board_item', 'board_repo', 'stream', 'valid_from', 'valid_to'] %}
    {{ exceptions.raise_compiler_error('stream_bezug row must have exactly stream, board_repo, board_item, valid_from and valid_to') }}
  {% endif %}
  {% if row.stream is not string or not modules.re.fullmatch('[a-z][a-z0-9-]{0,34}', row.stream)
      or row.board_repo is not string or not modules.re.fullmatch('[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', row.board_repo)
      or row.board_item is not number or row.board_item is string or row.board_item < 1 or row.board_item != row.board_item | int
      or row.valid_from is not string or not modules.re.fullmatch(hour_re, row.valid_from)
      or (row.valid_to is not none and (row.valid_to is not string or not modules.re.fullmatch(hour_re, row.valid_to) or row.valid_to <= row.valid_from)) %}
    {{ exceptions.raise_compiler_error('stream_bezug row has an invalid value: ' ~ row) }}
  {% endif %}
{% endfor %}
{% if rows | length == 0 %}
select cast(null as varchar) as stream, cast(null as varchar) as board_repo, cast(null as bigint) as board_item,
    cast(null as timestamp) as valid_from, cast(null as timestamp) as valid_to
where false
{% else %}
select * from (values
{% for row in rows %}
    (cast({{ literal(row.stream) }} as varchar), cast({{ literal(row.board_repo) }} as varchar), cast({{ row.board_item | int }} as bigint),
     cast({{ literal(row.valid_from) }} as timestamp),
     {% if row.valid_to is none %}cast(null as timestamp){% else %}cast({{ literal(row.valid_to) }} as timestamp){% endif %}){% if not loop.last %},{% endif %}
{% endfor %}
) as bezug (stream, board_repo, board_item, valid_from, valid_to)
{% endif %}
