{% set files = var('cur_files') %}
{% if files | length == 0 %}
  {{ exceptions.raise_compiler_error('cur_files must identify a delivered manifest snapshot') }}
{% endif %}
{% set exclusions = cur_exclusions_validated() %}

with selected as (
select
    identity_line_item_id as aws_line_id,
    "$path" as source_path,
    cast(line_item_usage_start_date as timestamp) as starts_at,
    cast(line_item_usage_end_date as timestamp) as ends_at,
    line_item_resource_id as resource_id,
    line_item_product_code as product_code,
    line_item_usage_type as usage_type,
    line_item_line_item_type as line_type,
    nullif(factory, '') as source_factory,
    nullif(cell, '') as source_cell,
    nullif(eks_cluster, '') as eks_cluster,
    coalesce(nullif(factory, ''), {{ literal(var('factory')) }}) as factory,
    coalesce(nullif(cell, ''), {{ literal(var('cell')) }}) as cell,
    -- The keys of the workspace layer (its SPEC.md 9.5 B4); the old stream tag names the base's own resources, so no fallback.
    nullif(regexp_extract(eks_namespace, '^stream-([a-z][a-z0-9-]*)$', 1), '') as namespace_stream,
    nullif(regexp_extract(karpenter_nodepool, '^workspace-own-([a-z][a-z0-9-]*)$', 1), '') as eigener_pool,
    nullif(regexp_extract(installation_pvc, '^[a-z0-9-]+/stream-([a-z][a-z0-9-]*)/', 1), '') as volume_stream,
    -- NAT and transfer are overhead before any Stream key; the NAT is an instance of spec.natTyp (SPEC.md 2.0, O6).
    -- Inter-region transfer bills as <from>-<to>-AWS-Out-Bytes / -AWS-In-Bytes under AmazonEC2.
    case when line_item_usage_type like '%DataTransfer%' or line_item_usage_type like '%NatGateway%'
        or line_item_usage_type like '%-AWS-Out-Bytes' or line_item_usage_type like '%-AWS-In-Bytes'
        or line_item_product_code = 'AWSDataTransfer'
        or (line_item_line_item_type = 'Usage' and line_item_product_code = 'AmazonEC2'
            and line_item_usage_type like {{ literal('%Usage:' ~ var('nat_typ')) }})
        then true else false end as is_network,
    coalesce(nullif(task, ''), 'unzugeordnet') as task,
    line_item_currency_code as waehrung,
    cast(line_item_unblended_cost as decimal(38, 12)) as gross_cost,
    cast(line_item_net_unblended_cost as decimal(38, 12)) as net_cost,
    cast(coalesce(line_item_net_unblended_cost, line_item_unblended_cost) as decimal(38, 12)) as cost,
    nullif(split_line_item_parent_resource_id, '') as parent_id,
    cast(split_line_item_split_cost as decimal(38, 12)) as split_cost,
    cast(split_line_item_unused_cost as decimal(38, 12)) as unused_cost,
    cast(split_line_item_net_split_cost as decimal(38, 12)) as net_split_cost,
    cast(split_line_item_net_unused_cost as decimal(38, 12)) as net_unused_cost,
    case when line_item_line_item_type = 'Usage' and line_item_product_code = 'AmazonEC2'
        and (line_item_usage_type like '%SpotUsage:%' or line_item_usage_type like '%BoxUsage:%')
        then true else false end as is_compute,
    case when line_item_usage_type like '%EBS:SnapshotUsage%' then 'snapshots'
        when line_item_usage_type like '%EBS:Volume%' then 'volumes'
        else 'compute' end as kosten_art,
    {{ literal(var('snapshot_id')) }} as snapshot_id,
    cast({{ literal(var('source_stand')) }} as timestamp) as quelle_stand
from {% if target.name == 'test' %}{{ ref('cur_rows') }}{% else %}{{ source('cur', 'rows') }}{% endif %}
where billing_period = {{ literal(var('billing_month')) }}
and "$path" in (
  {% for file in files %}
    {{ literal(file) }}{% if not loop.last %},{% endif %}
  {% endfor %}
)
-- The export may carry a second installation of the account; only lines tagged with this installation or its cluster belong to this ledger.
and (nullif(cell, '') = {{ literal(var('cell')) }} or nullif(eks_cluster, '') = {{ literal(var('cell')) }})
{% for exc in exclusions %}
-- Exclusion of another cluster's mislabelled lines (spec.kosten.curAusschluesse); never excludes the own cluster or NULL fields.
and not coalesce(
  nullif(eks_cluster, '') = {{ literal(exc.eks_cluster) }}
  and nullif(task, '') = {{ literal(exc.task) }}
  and cast(line_item_usage_start_date as timestamp) > cast({{ literal(exc.starts_after_sql) }} as timestamp)
  and cast(line_item_usage_start_date as timestamp) < cast({{ literal(exc.ends_before_sql) }} as timestamp),
  false
)
{% endfor %}
), keyed as (
select selected.*,
    case when is_network then 'unzugeordnet'
        else coalesce(namespace_stream, eigener_pool, volume_stream, 'unzugeordnet') end as stream
from selected
)
{% set identity_components = ['snapshot_id', 'source_path', 'aws_line_id', cur_identity_timestamp('starts_at'), cur_identity_timestamp('ends_at')] %}
select
    -- AWS IDs are partition-scoped; length prefixes keep tuple components unambiguous.
    case when aws_line_id is null or source_path is null or starts_at is null or ends_at is null
        then cast(null as varchar)
        else concat(
            {% for component in identity_components %}
            cast(length({{ component }}) as varchar), ':', {{ component }}{% if not loop.last %},{% endif %}
            {% endfor %}
        ) end as line_id,
    keyed.*
from keyed
