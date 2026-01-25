-- ╔═══════════════════════════════════════════════════════════════════════════╗
-- ║                    FABRIC ENVIRONMENT MAPPING VIEWS                       ║
-- ╠═══════════════════════════════════════════════════════════════════════════╣
-- ║  Purpose     : Maps DEV/UAT/PROD environment artifacts for CI/CD         ║
-- ║                parameterization. Enables automatic substitution of        ║
-- ║                environment-specific GUIDs, connection strings, and IDs    ║
-- ║                when promoting Fabric artifacts between environments.      ║
-- ║                                                                           ║
-- ║  Target      : fabric-cicd deployments via Azure DevOps                   ║
-- ║                                                                           ║
-- ║  Canonical   : DEV is the source of truth. All mappings are LEFT JOINed   ║
-- ║  Source        from DEV to UAT/PROD. Items that exist only in UAT/PROD    ║
-- ║                will NOT appear in these views.                            ║
-- ║                                                                           ║
-- ║  Output      : All views produce a consistent schema:                     ║
-- ║                  - item_name  : Canonical name of the artifact            ║
-- ║                  - item_type  : Category (Connection, Workspace, etc.)    ║
-- ║                  - id_dev     : DEV environment identifier (never NULL)   ║
-- ║                  - id_uat     : UAT environment identifier (may be NULL)  ║
-- ║                  - id_prod    : PROD environment identifier (may be NULL) ║
-- ║                                                                           ║
-- ║  NULL Values : A NULL in id_uat or id_prod indicates the artifact does    ║
-- ║                not exist in that environment. Downstream CI/CD tooling    ║
-- ║                should handle NULLs appropriately (skip or error).         ║
-- ║                                                                           ║
-- ║  Naming      : This file assumes the following naming conventions:        ║
-- ║  Conventions   - Connections : conn_<name>_dev, conn_<name>_uat,          ║
-- ║                                conn_<name>_prd                            ║
-- ║                  - Workspaces : <Name> - DEV, <Name> - UAT, <Name>        ║
-- ║                  - PROD workspaces start with 'DATA ' and have no suffix  ║
-- ║                                                                           ║
-- ║  Case        : All string comparisons are case-INSENSITIVE via UPPER().   ║
-- ║  Sensitivity                                                              ║
-- ╚═══════════════════════════════════════════════════════════════════════════╝


-- ┌───────────────────────────────────────────────────────────────────────────┐
-- │ VIEW 1: vw_env_map_connections                                            │
-- ├───────────────────────────────────────────────────────────────────────────┤
-- │ Maps tenant connections across environments using suffix naming convention│
-- │                                                                           │
-- │ Source Table  : dbo.tenant_connections                                    │
-- │ Filter        : display_name LIKE 'conn_%' with suffix '_dev|_uat|_prd'   │
-- │ Matching      : Strips environment suffix to derive base_name, then joins │
-- │                 DEV → UAT → PROD on base_name                             │
-- │                                                                           │
-- │ Example:                                                                  │
-- │   conn_sales_dev  ─┐                                                      │
-- │   conn_sales_uat  ─┼─► base_name = 'conn_sales' ─► single output row     │
-- │   conn_sales_prd  ─┘                                                      │
-- └───────────────────────────────────────────────────────────────────────────┘
CREATE OR ALTER VIEW dbo.vw_env_map_connections AS

WITH cte_base AS (
    -- Extract base name by removing the 4-character environment suffix (_dev, _uat, _prd)
    -- and classify each connection by its environment
    SELECT
        -- Remove suffix to get canonical base name (e.g., 'conn_sales_dev' → 'conn_sales')
        LEFT(display_name, LEN(display_name) - 4) AS base_name,
        display_name,
        connection_id,
        -- Classify environment based on suffix (case-insensitive)
        CASE
            WHEN UPPER(display_name) LIKE '%\_PRD' ESCAPE '\' THEN 'prod'
            WHEN UPPER(display_name) LIKE '%\_UAT' ESCAPE '\' THEN 'uat'
            WHEN UPPER(display_name) LIKE '%\_DEV' ESCAPE '\' THEN 'dev'
        END AS env_flag
    FROM dbo.tenant_connections
    WHERE UPPER(display_name) LIKE 'CONN\_%' ESCAPE '\'                      -- Must start with 'conn_'
      AND (                                                                   -- Must end with env suffix
              UPPER(display_name) LIKE '%\_DEV' ESCAPE '\'
           OR UPPER(display_name) LIKE '%\_UAT' ESCAPE '\'
           OR UPPER(display_name) LIKE '%\_PRD' ESCAPE '\'
          )
),

-- Pivot each environment into separate CTEs for joining
cte_dev AS (
    SELECT base_name, connection_id
    FROM cte_base
    WHERE env_flag = 'dev'
),
cte_uat AS (
    SELECT base_name, connection_id
    FROM cte_base
    WHERE env_flag = 'uat'
),
cte_prod AS (
    SELECT base_name, connection_id
    FROM cte_base
    WHERE env_flag = 'prod'
)

-- DEV is canonical: LEFT JOIN ensures all DEV connections appear even if UAT/PROD missing
SELECT
    d.base_name         AS item_name,
    'Connection'        AS item_type,
    d.connection_id     AS id_dev,
    u.connection_id     AS id_uat,
    p.connection_id     AS id_prod
FROM cte_dev d
LEFT JOIN cte_uat u
    ON d.base_name = u.base_name
LEFT JOIN cte_prod p
    ON d.base_name = p.base_name;
GO


-- ┌───────────────────────────────────────────────────────────────────────────┐
-- │ VIEW 2: vw_env_map_sql_endpoints                                          │
-- ├───────────────────────────────────────────────────────────────────────────┤
-- │ Maps SQL endpoint connection strings across environments                  │
-- │                                                                           │
-- │ Source Table  : dbo.sql_endpoint_connections                              │
-- │ Environment   : Determined by workspace name:                             │
-- │   Detection     - DEV  : workspace_name ends with ' - DEV'                │
-- │                  - UAT  : workspace_name ends with ' - UAT'               │
-- │                  - PROD : workspace_name starts with 'DATA ' and has      │
-- │                           NO environment suffix                           │
-- │                                                                           │
-- │ Matching      : Joins on item_name + item_type across environments        │
-- └───────────────────────────────────────────────────────────────────────────┘
CREATE OR ALTER VIEW dbo.vw_env_map_sql_endpoints AS

WITH cte_dev AS (
    -- DEV: workspace name ends with ' - DEV' (case-insensitive)
    SELECT
        item_name,
        item_type,
        connection_string
    FROM dbo.sql_endpoint_connections
    WHERE UPPER(workspace_name) LIKE '% - DEV'
),
cte_uat AS (
    -- UAT: workspace name ends with ' - UAT' (case-insensitive)
    SELECT
        item_name,
        item_type,
        connection_string
    FROM dbo.sql_endpoint_connections
    WHERE UPPER(workspace_name) LIKE '% - UAT'
),
cte_prod AS (
    -- PROD: workspace starts with 'DATA ' but has NO environment suffix
    -- This excludes any workspace ending in ' - DEV' or ' - UAT'
    SELECT
        item_name,
        item_type,
        connection_string
    FROM dbo.sql_endpoint_connections
    WHERE UPPER(workspace_name) LIKE 'DATA %'
      AND UPPER(workspace_name) NOT LIKE '% - DEV'
      AND UPPER(workspace_name) NOT LIKE '% - UAT'
)

-- DEV is canonical: LEFT JOIN ensures all DEV endpoints appear
SELECT
    d.item_name                 AS item_name,
    'SQL Connection String'     AS item_type,
    d.connection_string         AS id_dev,
    u.connection_string         AS id_uat,
    p.connection_string         AS id_prod
FROM cte_dev d
LEFT JOIN cte_uat u
    ON  d.item_name = u.item_name
    AND d.item_type = u.item_type
LEFT JOIN cte_prod p
    ON  d.item_name = p.item_name
    AND d.item_type = p.item_type;
GO


-- ┌───────────────────────────────────────────────────────────────────────────┐
-- │ VIEW 3: vw_env_map_workspace_items                                        │
-- ├───────────────────────────────────────────────────────────────────────────┤
-- │ Maps workspace item GUIDs across environments                             │
-- │                                                                           │
-- │ Source Table  : dbo.workspace_items                                       │
-- │ Environment   : Same detection logic as vw_env_map_sql_endpoints          │
-- │   Detection     (workspace name suffix pattern)                           │
-- │                                                                           │
-- │ Included      : Only specific item types relevant to CI/CD deployment:    │
-- │   Items         - Lakehouse, Warehouse, SQLEndpoint, DataPipeline         │
-- │                  - Report, SemanticModel, Reflex                          │
-- │                  - Notebooks matching 'nb_100*' or 'nb_400*' patterns     │
-- │                                                                           │
-- │ Excluded      : System-generated and sample items (see WHERE clause)      │
-- │   Items                                                                   │
-- │                                                                           │
-- │ ┌─────────────────────────────────────────────────────────────────────┐   │
-- │ │ CUSTOMIZATION: Hardcoded Exclusions                                 │   │
-- │ ├─────────────────────────────────────────────────────────────────────┤   │
-- │ │ The WHERE clause excludes specific items that should NOT be         │   │
-- │ │ deployed via CI/CD. Modify these to fit your environment:           │   │
-- │ │                                                                     │   │
-- │ │ 1. Pattern exclusions (line ~217):                                  │   │
-- │ │    AND UPPER(d.name) NOT LIKE '%USAGE METRICS%'                     │   │
-- │ │    → Excludes auto-generated usage tracking reports                 │   │
-- │ │    → Add similar patterns for other auto-generated items            │   │
-- │ │                                                                     │   │
-- │ │ 2. Explicit exclusions (line ~218):                                 │   │
-- │ │    AND d.name NOT IN ('Potential Outage Detection...', 'Example')   │   │
-- │ │    → Excludes specific sample/demo items by exact name              │   │
-- │ │    → Add/remove items as needed for your tenant                     │   │
-- │ │                                                                     │   │
-- │ │ 3. Notebook patterns (line ~214-215):                               │   │
-- │ │    OR UPPER(d.name) LIKE 'NB\_100%' ESCAPE '\'                      │   │
-- │ │    → Include only notebooks matching your naming convention         │   │
-- │ │    → Modify patterns to match your notebook naming scheme           │   │
-- │ └─────────────────────────────────────────────────────────────────────┘   │
-- └───────────────────────────────────────────────────────────────────────────┘
CREATE OR ALTER VIEW dbo.vw_env_map_workspace_items AS

WITH cte_dev AS (
    -- DEV: workspace name ends with ' - DEV'
    SELECT
        name,
        type,
        guid
    FROM dbo.workspace_items
    WHERE UPPER(workspace_name) LIKE '% - DEV'
),
cte_uat AS (
    -- UAT: workspace name ends with ' - UAT'
    SELECT
        name,
        type,
        guid
    FROM dbo.workspace_items
    WHERE UPPER(workspace_name) LIKE '% - UAT'
),
cte_prod AS (
    -- PROD: workspace starts with 'DATA ' but has NO environment suffix
    SELECT
        name,
        type,
        guid
    FROM dbo.workspace_items
    WHERE UPPER(workspace_name) LIKE 'DATA %'
      AND UPPER(workspace_name) NOT LIKE '% - DEV'
      AND UPPER(workspace_name) NOT LIKE '% - UAT'
)

-- DEV is canonical: LEFT JOIN ensures all DEV items appear
SELECT
    d.name      AS item_name,
    d.type      AS item_type,
    d.guid      AS id_dev,
    u.guid      AS id_uat,
    p.guid      AS id_prod
FROM cte_dev d
LEFT JOIN cte_uat u
    ON  d.name = u.name
    AND d.type = u.type
LEFT JOIN cte_prod p
    ON  d.name = p.name
    AND d.type = p.type
WHERE
    -- ═══════════════════════════════════════════════════════════════════════
    -- ITEM TYPE FILTER: Only include artifact types relevant to CI/CD
    -- Modify this list to add/remove item types for your deployment needs
    -- ═══════════════════════════════════════════════════════════════════════
    (
        d.type IN (
            'Lakehouse',
            'Warehouse',
            'SQLEndpoint',
            'DataPipeline',
            'Report',
            'SemanticModel',
            'Reflex'
        )
        -- Include specific notebook naming patterns
        -- CUSTOMIZE: Modify these patterns to match your notebook naming convention
        OR UPPER(d.name) LIKE 'NB\_100%' ESCAPE '\'
        OR UPPER(d.name) LIKE 'NB\_400%' ESCAPE '\'
    )
    -- ═══════════════════════════════════════════════════════════════════════
    -- EXCLUSIONS: Items that should NOT be deployed via CI/CD
    -- CUSTOMIZE: Add or remove exclusions based on your tenant's artifacts
    -- ═══════════════════════════════════════════════════════════════════════
    -- Exclude auto-generated usage metrics reports (created by Power BI)
    AND UPPER(d.name) NOT LIKE '%USAGE METRICS%'
    -- Exclude known sample/demo items - add your own exclusions here
    AND d.name NOT IN (
        'Potential Outage Detection for Orders',    -- Sample Reflex item
        'Example'                                   -- Generic sample item
    );
GO


-- ┌───────────────────────────────────────────────────────────────────────────┐
-- │ VIEW 4: vw_env_map_workspaces                                             │
-- ├───────────────────────────────────────────────────────────────────────────┤
-- │ Maps workspace IDs across environments                                    │
-- │                                                                           │
-- │ Source Table  : dbo.workspace_items (grouped by workspace)                │
-- │ Filter        : Only workspaces starting with 'DATA '                     │
-- │                                                                           │
-- │ Environment   : Determined by workspace name suffix:                      │
-- │   Detection     - DEV  : ends with ' - DEV'                               │
-- │                  - UAT  : ends with ' - UAT'                              │
-- │                  - PROD : no suffix (just 'DATA <Name>')                  │
-- │                                                                           │
-- │ Base Name     : Derived by stripping ' - DEV' or ' - UAT' suffix          │
-- │                 e.g., 'DATA Sales - DEV' → 'DATA Sales'                   │
-- └───────────────────────────────────────────────────────────────────────────┘
CREATE OR ALTER VIEW dbo.vw_env_map_workspaces AS

WITH cte_base AS (
    -- Extract base workspace name and classify by environment
    SELECT
        -- Remove environment suffix to get canonical base name
        CASE
            WHEN UPPER(workspace_name) LIKE '% - DEV'
                THEN LEFT(workspace_name, LEN(workspace_name) - 6)  -- Remove ' - DEV' (6 chars)
            WHEN UPPER(workspace_name) LIKE '% - UAT'
                THEN LEFT(workspace_name, LEN(workspace_name) - 6)  -- Remove ' - UAT' (6 chars)
            ELSE workspace_name                                     -- PROD has no suffix
        END AS base_name,
        workspace_id,
        -- Classify environment based on suffix
        CASE
            WHEN UPPER(workspace_name) LIKE '% - DEV' THEN 'dev'
            WHEN UPPER(workspace_name) LIKE '% - UAT' THEN 'uat'
            ELSE 'prod'                                             -- No suffix = PROD
        END AS env_flag
    FROM dbo.workspace_items
    WHERE UPPER(workspace_name) LIKE 'DATA %'                       -- Only 'DATA ' prefixed workspaces
    GROUP BY
        workspace_name,
        workspace_id
),

-- Pivot each environment into separate CTEs for joining
cte_dev AS (
    SELECT base_name, workspace_id
    FROM cte_base
    WHERE env_flag = 'dev'
),
cte_uat AS (
    SELECT base_name, workspace_id
    FROM cte_base
    WHERE env_flag = 'uat'
),
cte_prod AS (
    SELECT base_name, workspace_id
    FROM cte_base
    WHERE env_flag = 'prod'
)

-- DEV is canonical: LEFT JOIN ensures all DEV workspaces appear
SELECT
    d.base_name         AS item_name,
    'Workspace'         AS item_type,
    d.workspace_id      AS id_dev,
    u.workspace_id      AS id_uat,
    p.workspace_id      AS id_prod
FROM cte_dev d
LEFT JOIN cte_uat u
    ON d.base_name = u.base_name
LEFT JOIN cte_prod p
    ON d.base_name = p.base_name;
GO


-- ┌───────────────────────────────────────────────────────────────────────────┐
-- │ VIEW 5: vw_env_map_all                                                    │
-- ├───────────────────────────────────────────────────────────────────────────┤
-- │ Unified view combining all environment mappings                           │
-- │                                                                           │
-- │ Purpose       : Single query interface for CI/CD tooling to retrieve      │
-- │                 all environment mappings in one call                      │
-- │                                                                           │
-- │ Sources       : UNION ALL of:                                             │
-- │                  - vw_env_map_workspaces      (Workspace IDs)             │
-- │                  - vw_env_map_sql_endpoints   (SQL connection strings)    │
-- │                  - vw_env_map_connections     (Tenant connection IDs)     │
-- │                  - vw_env_map_workspace_items (Artifact GUIDs)            │
-- │                                                                           │
-- │ Output Schema : item_name, item_type, id_dev, id_uat, id_prod             │
-- │                                                                           │
-- │ Usage         : SELECT * FROM dbo.vw_env_map_all                          │
-- │                 WHERE id_uat IS NOT NULL   -- Only items in UAT           │
-- │                   AND id_prod IS NOT NULL  -- Only items in all envs      │
-- └───────────────────────────────────────────────────────────────────────────┘
CREATE OR ALTER VIEW dbo.vw_env_map_all AS

-- Workspace mappings (Workspace IDs)
SELECT
    item_name,
    item_type,
    id_dev,
    id_uat,
    id_prod
FROM dbo.vw_env_map_workspaces

UNION ALL

-- SQL endpoint mappings (Connection strings)
SELECT
    item_name,
    item_type,
    id_dev,
    id_uat,
    id_prod
FROM dbo.vw_env_map_sql_endpoints

UNION ALL

-- Tenant connection mappings (Connection IDs)
SELECT
    item_name,
    item_type,
    id_dev,
    id_uat,
    id_prod
FROM dbo.vw_env_map_connections

UNION ALL

-- Workspace item mappings (Artifact GUIDs)
SELECT
    item_name,
    item_type,
    id_dev,
    id_uat,
    id_prod
FROM dbo.vw_env_map_workspace_items;
GO
