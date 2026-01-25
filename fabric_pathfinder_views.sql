-- =============================================================================
-- FABRIC ENVIRONMENT MAPPING VIEWS
-- =============================================================================
-- Purpose: Maps DEV/UAT/PROD environment artifacts for CI/CD parameterization
-- Target:  fabric-cicd via Azure DevOps
-- =============================================================================


-- -----------------------------------------------------------------------------
-- 1. vw_env_map_connections
-- -----------------------------------------------------------------------------
-- Maps tenant connections across environments by naming convention (_dev/_uat/_prd)
-- Source: tenant_connections where display_name LIKE 'conn_%'
-- -----------------------------------------------------------------------------
CREATE OR ALTER VIEW dbo.vw_env_map_connections AS

WITH cte_base AS (
    SELECT CASE 
               WHEN display_name LIKE '%_prd' THEN REPLACE(display_name, '_prd', '')
               WHEN display_name LIKE '%_uat' THEN REPLACE(display_name, '_uat', '')
               WHEN display_name LIKE '%_dev' THEN REPLACE(display_name, '_dev', '')
           END AS base_name
         , display_name
         , connection_id
         , CASE 
               WHEN display_name LIKE '%_prd' THEN 'prod'
               WHEN display_name LIKE '%_uat' THEN 'uat'
               WHEN display_name LIKE '%_dev' THEN 'dev'
           END AS env_flag
    FROM dbo.tenant_connections
    WHERE display_name LIKE 'conn_%'
      AND RIGHT(display_name, 3) IN ('dev', 'uat', 'prd')
)
, cte_dev AS (
    SELECT base_name, connection_id FROM cte_base WHERE env_flag = 'dev'
)
, cte_uat AS (
    SELECT base_name, connection_id FROM cte_base WHERE env_flag = 'uat'
)
, cte_prod AS (
    SELECT base_name, connection_id FROM cte_base WHERE env_flag = 'prod'
)
SELECT p.base_name           AS item_name
     , 'Connection'          AS item_type
     , d.connection_id       AS id_dev
     , u.connection_id       AS id_uat
     , p.connection_id       AS id_prod
FROM cte_prod p
LEFT JOIN cte_dev d
    ON p.base_name = d.base_name
LEFT JOIN cte_uat u
    ON p.base_name = u.base_name
;
GO


-- -----------------------------------------------------------------------------
-- 2. vw_env_map_sql_endpoints
-- -----------------------------------------------------------------------------
-- Maps SQL endpoint connection strings across environments by workspace name
-- Source: sql_endpoint_connections filtered by workspace naming patterns
-- -----------------------------------------------------------------------------
CREATE OR ALTER VIEW dbo.vw_env_map_sql_endpoints AS

WITH cte_dev AS (
    SELECT item_name
         , item_type
         , connection_string
    FROM dbo.sql_endpoint_connections
    WHERE UPPER(workspace_name) LIKE '%DEV%'
)
, cte_uat AS (
    SELECT item_name
         , item_type
         , connection_string
    FROM dbo.sql_endpoint_connections
    WHERE UPPER(workspace_name) LIKE '%UAT%'
)
, cte_prod AS (
    SELECT item_name
         , item_type
         , connection_string
    FROM dbo.sql_endpoint_connections
    WHERE UPPER(workspace_name) LIKE 'DATA%'
      AND UPPER(workspace_name) NOT LIKE '%DEV%'
      AND UPPER(workspace_name) NOT LIKE '%UAT%'
)
SELECT d.item_name               AS item_name
     , 'SQL Connection String'   AS item_type
     , d.connection_string       AS id_dev
     , u.connection_string       AS id_uat
     , p.connection_string       AS id_prod
FROM cte_dev d
INNER JOIN cte_uat u
    ON d.item_name = u.item_name
   AND d.item_type = u.item_type
INNER JOIN cte_prod p
    ON d.item_name = p.item_name
   AND d.item_type = p.item_type
;
GO


-- -----------------------------------------------------------------------------
-- 3. vw_env_map_workspace_items
-- -----------------------------------------------------------------------------
-- Maps workspace item GUIDs across environments by workspace name + item name/type
-- Source: workspace_items filtered by workspace naming patterns and item types
-- No column changes required
-- -----------------------------------------------------------------------------
CREATE OR ALTER VIEW dbo.vw_env_map_workspace_items AS

WITH cte_dev AS (
    SELECT name
         , type
         , guid
    FROM dbo.workspace_items
    WHERE UPPER(workspace_name) LIKE '%DEV%'
)
, cte_uat AS (
    SELECT name
         , type
         , guid
    FROM dbo.workspace_items
    WHERE UPPER(workspace_name) LIKE '%UAT%'
)
, cte_prod AS (
    SELECT name
         , type
         , guid
    FROM dbo.workspace_items
    WHERE UPPER(workspace_name) LIKE 'DATA%'
      AND UPPER(workspace_name) NOT LIKE '%DEV%'
      AND UPPER(workspace_name) NOT LIKE '%UAT%'
)
SELECT d.name   AS item_name
     , d.type   AS item_type
     , d.guid   AS id_dev
     , u.guid   AS id_uat
     , p.guid   AS id_prod
FROM cte_dev d
LEFT JOIN cte_uat u
    ON d.name = u.name
   AND d.type = u.type
LEFT JOIN cte_prod p
    ON d.name = p.name
   AND d.type = p.type
WHERE (
          d.type IN ('Lakehouse', 'Warehouse', 'SQLEndpoint', 'DataPipeline', 'Report', 'SemanticModel', 'Reflex')
          OR d.name LIKE 'nb_100%'
          OR d.name LIKE 'nb_400%'
     )
     AND d.name NOT LIKE '%Usage Metrics%'
     AND d.name NOT IN ('Potential Outage Detection for Orders', 'Example')
;
GO


-- -----------------------------------------------------------------------------
-- 4. vw_env_map_workspaces
-- -----------------------------------------------------------------------------
-- Maps workspace IDs across environments by naming convention ( - DEV/ - UAT/none)
-- Source: workspace_items grouped by workspace, filtered by 'DATA %' pattern
-- No column changes required
-- -----------------------------------------------------------------------------
CREATE OR ALTER VIEW dbo.vw_env_map_workspaces AS

WITH cte_base AS (
    SELECT CASE 
               WHEN workspace_name LIKE '% - DEV' THEN REPLACE(workspace_name, ' - DEV', '')
               WHEN workspace_name LIKE '% - UAT' THEN REPLACE(workspace_name, ' - UAT', '')
               ELSE workspace_name
           END AS base_name
         , workspace_id
         , CASE 
               WHEN UPPER(workspace_name) NOT LIKE '%-%' THEN 'prod'
               WHEN UPPER(workspace_name) LIKE '%UAT%' THEN 'uat'
               WHEN UPPER(workspace_name) LIKE '%DEV%' THEN 'dev'
           END AS env_flag
    FROM dbo.workspace_items
    WHERE UPPER(workspace_name) LIKE 'DATA %'
    GROUP BY workspace_name
           , workspace_id
)
, cte_dev AS (
    SELECT base_name, workspace_id FROM cte_base WHERE env_flag = 'dev'
)
, cte_uat AS (
    SELECT base_name, workspace_id FROM cte_base WHERE env_flag = 'uat'
)
, cte_prod AS (
    SELECT base_name, workspace_id FROM cte_base WHERE env_flag = 'prod'
)
SELECT p.base_name       AS item_name
     , 'Workspace'       AS item_type
     , d.workspace_id    AS id_dev
     , u.workspace_id    AS id_uat
     , p.workspace_id    AS id_prod
FROM cte_prod p
LEFT JOIN cte_dev d
    ON p.base_name = d.base_name
LEFT JOIN cte_uat u
    ON p.base_name = u.base_name
;
GO


-- -----------------------------------------------------------------------------
-- 5. vw_env_map_all
-- -----------------------------------------------------------------------------
-- Unions all environment mappings into a single view
-- Columns: item_name, item_type, id_dev, id_uat, id_prod
-- No changes required
-- -----------------------------------------------------------------------------
CREATE OR ALTER VIEW dbo.vw_env_map_all AS

SELECT item_name
     , item_type
     , id_dev
     , id_uat
     , id_prod
FROM dbo.vw_env_map_workspaces

UNION ALL

SELECT item_name
     , item_type
     , id_dev
     , id_uat
     , id_prod
FROM dbo.vw_env_map_sql_endpoints

UNION ALL

SELECT item_name
     , item_type
     , id_dev
     , id_uat
     , id_prod
FROM dbo.vw_env_map_connections

UNION ALL

SELECT item_name
     , item_type
     , id_dev
     , id_uat
     , id_prod
FROM dbo.vw_env_map_workspace_items
;
GO