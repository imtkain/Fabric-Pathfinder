# Fabric Pathfinder

Tenant-wide inventory collection and cross-environment artifact mapping for Microsoft Fabric CI/CD workflows.

## TL;DR

1. Import `nb_000_fabric_pathfinder.ipynb` into a Fabric workspace
2. Run the notebook to populate `wh_integration` with tenant inventory
3. Execute `fabric_pathfinder_views.sql` in the warehouse to create environment mapping views
4. Query `vw_env_map_all` to get DEV/UAT/PROD artifact mappings for CI/CD parameterization

<img width="1246" height="429" alt="image" src="https://github.com/user-attachments/assets/fbc0be43-ceba-47a1-9797-0aa6d08f2de2" />

## Table of Contents

- [Why This Exists](#why-this-exists)
- [Prerequisites](#prerequisites)
- [Files](#files)
- [How It Works](#how-it-works)
- [Usage](#usage)
- [Naming Convention Requirements](#naming-convention-requirements)
- [Customizing the Views](#customizing-the-views)
- [Authentication](#authentication)
- [Troubleshooting](#troubleshooting)
- [Limitations](#limitations)
- [References](#references)

## Why This Exists

Promoting Fabric artifacts between environments (DEV to UAT to PROD) requires replacing environment-specific identifiers: workspace IDs, connection GUIDs, SQL connection strings, and item references. Manually tracking these mappings is error-prone and doesn't scale.

Fabric Pathfinder solves this by:

1. **Inventorying your tenant** via Fabric REST APIs (the notebook)
2. **Mapping artifacts across environments** using naming conventions (the SQL views)

### Vacation and Offboarding Coverage

Beyond CI/CD, the inventory provides critical visibility into artifact ownership. When someone goes on vacation or leaves the organization, you need to know what they own. Microsoft Entra ID's 30-day sign-in requirement can result in account deletion, and with it, orphaned artifacts that nobody knows exist until something breaks.

The `workspace_role_assignments` table captures who has access to what, enabling proactive ownership transfers before access is lost.

> **Coming Soon: Fabric Usurp**
>
> A companion project using undocumented APIs that enables non-SPN users to take over all objects in a specified workspace in one shot, without the UI, from a notebook. This will streamline bulk ownership transfers during offboarding.

The output supports two CI/CD approaches:

- **fabric-cicd**: Generate parameter files for Azure DevOps deployments
- **Fabric Deployment Pipelines**: Validate Variable Library completeness by comparing mapped artifacts against configured value sets before promotion

## Prerequisites

> **Admin API Access Required**
>
> This notebook uses the Fabric Admin API. Requirements:
> - **User mode:** The executing user must have Fabric tenant administrator rights.
> - **SPN mode:** A Fabric Administrator must enable the following tenant settings:
>   - `Service principals can use Fabric APIs` (Developer settings)
>   - `Service principals can access read-only admin APIs` (Admin API settings)
>
>   The SPN's security group must be added to both settings.

Additional requirements:

- A Fabric workspace with capacity (F or P SKU)
- Permission to create a Warehouse in the target workspace
- Artifacts following the naming conventions described below (or willingness to refactor the views)

## Files

| File | Description |
|------|-------------|
| `nb_000_fabric_pathfinder.ipynb` | PySpark notebook that collects tenant inventory via REST APIs and writes to `wh_integration` |
| `fabric_pathfinder_views.sql` | SQL views that map artifacts across DEV/UAT/PROD environments |
| `claude.md` | Code style guide for contributors |

## How It Works

### Step 1: Notebook Populates Inventory Tables

The notebook calls Fabric REST APIs to collect tenant metadata and writes to these tables in `wh_integration`:

> **Warning: Non-Admin API Visibility**
>
> Non-Admin APIs only return resources the authenticating identity has access to. For example, if your service principal does not have access to certain connections, those connections will not appear in the inventory.

| Table | API Type | Description | Used by Views |
|-------|----------|-------------|---------------|
| `workspace_items` | Admin | All Fabric items (reports, lakehouses, notebooks, etc.) with workspace context | Yes |
| `tenant_connections` | Non-Admin | Tenant-level connection definitions | Yes |
| `sql_endpoint_connections` | Non-Admin | SQL connection strings for Warehouses and Lakehouses | Yes |
| `item_schedules` | Non-Admin | Refresh schedules for Dataflows and Semantic Models | No |
| `workspace_role_assignments` | Non-Admin | User/group/SPN role assignments per workspace | No |
| `capacities` | Non-Admin | Fabric capacities (F-SKUs) with region and state | No |
| `gateways` | Non-Admin | On-premises, personal, and VNet gateways | No |
| `workspace_git_connections` | Admin | Git integration status per workspace | No |

### Step 2: Views Map Artifacts Across Environments

The SQL views read from the inventory tables and correlate artifacts across environments using naming conventions:

```
workspace_items ─────────────────► vw_env_map_workspace_items ───┐
workspace_items (grouped) ───────► vw_env_map_workspaces ────────┤
tenant_connections ──────────────► vw_env_map_connections ───────┼──► vw_env_map_all
sql_endpoint_connections ────────► vw_env_map_sql_endpoints ─────┘
```

All views produce a consistent output schema:

| Column | Description |
|--------|-------------|
| `item_name` | Canonical artifact name (environment suffix stripped) |
| `item_type` | Category: Workspace, Connection, SQL Connection String, or item type |
| `id_dev` | DEV environment identifier (GUID, connection string, etc.) |
| `id_uat` | UAT environment identifier (NULL if not found) |
| `id_prod` | PROD environment identifier (NULL if not found) |

**DEV is the canonical source.** All views LEFT JOIN from DEV, so:
- `id_dev` is never NULL
- Artifacts that exist only in UAT or PROD will not appear
- NULL values in `id_uat` or `id_prod` indicate missing artifacts in those environments

## Usage

### 1. Import and Configure the Notebook

Upload `nb_000_fabric_pathfinder.ipynb` to your Fabric workspace. Configure the authentication section:

```python
# Authentication mode: "user" for interactive, "spn" for service principal
auth_mode = "user"

# For SPN mode, configure Key Vault secrets:
KEY_VAULT_NAME = "your-keyvault-name"
```

### 2. Run the Notebook

Execute all cells or call `refresh_all()` directly. The notebook will:

1. Create `wh_integration` warehouse if it doesn't exist
2. Fetch data from Fabric REST APIs
3. Write to all 8 inventory tables (full overwrite)

Typical runtime: 2-10 minutes depending on tenant size.

### 3. Create the Views

Open `wh_integration` in Fabric and execute `fabric_pathfinder_views.sql`. This creates:

- `vw_env_map_connections`
- `vw_env_map_sql_endpoints`
- `vw_env_map_workspace_items`
- `vw_env_map_workspaces`
- `vw_env_map_all` (unified view)

### 4. Query Environment Mappings

```sql
-- All mappings
SELECT * FROM dbo.vw_env_map_all;

-- Only artifacts present in all three environments
SELECT * FROM dbo.vw_env_map_all
WHERE id_uat IS NOT NULL
  AND id_prod IS NOT NULL;

-- Find artifacts missing from PROD
SELECT * FROM dbo.vw_env_map_all
WHERE id_prod IS NULL;

-- Specific item types
SELECT * FROM dbo.vw_env_map_all
WHERE item_type = 'Lakehouse';
```

## Naming Convention Requirements

The views rely on consistent naming conventions to identify environments. **If your naming differs, you must modify the views.**

### Workspaces

| Environment | Pattern | Example |
|-------------|---------|---------|
| DEV | `<Name> - DEV` | `DATA Sales - DEV` |
| UAT | `<Name> - UAT` | `DATA Sales - UAT` |
| PROD | `<Name>` (no suffix) | `DATA Sales` |

Additionally, workspaces must start with `DATA ` to be included in `vw_env_map_workspaces`.

### Connections

| Environment | Pattern | Example |
|-------------|---------|---------|
| DEV | `conn_<name>_dev` | `conn_sales_dev` |
| UAT | `conn_<name>_uat` | `conn_sales_uat` |
| PROD | `conn_<name>_prd` | `conn_sales_prd` |

Connections must start with `conn_` to be included.

### Workspace Items (Lakehouses, Warehouses, etc.)

Items are matched by **name and type** across workspaces. Environment detection uses the workspace name pattern (same as above).

Example: A Lakehouse named `lh_sales` in workspace `DATA Sales - DEV` maps to `lh_sales` in `DATA Sales - UAT` and `DATA Sales`.

### SQL Endpoints

SQL endpoint connection strings are matched by **item name and type** across workspaces, using the same workspace naming pattern.

## Customizing the Views

If your naming conventions differ, modify the views in `fabric_pathfinder_views.sql`.

### Changing Workspace Patterns

Find the environment detection logic in each view:

```sql
-- Current: workspace ends with ' - DEV'
WHERE UPPER(workspace_name) LIKE '% - DEV'

-- Example: workspace contains '_DEV_'
WHERE UPPER(workspace_name) LIKE '%\_DEV\_%' ESCAPE '\'
```

### Changing Connection Patterns

Find the connection suffix logic in `vw_env_map_connections`:

```sql
-- Current: connection ends with '_dev', '_uat', '_prd'
WHERE UPPER(display_name) LIKE 'CONN\_%' ESCAPE '\'
  AND UPPER(display_name) LIKE '%\_DEV' ESCAPE '\'

-- Example: connection ends with '.dev', '.uat', '.prod'
WHERE UPPER(display_name) LIKE 'CONN\_%' ESCAPE '\'
  AND UPPER(display_name) LIKE '%.DEV'
```

### Changing Included Item Types

Find the item type filter in `vw_env_map_workspace_items`:

```sql
d.type IN (
    'Lakehouse',
    'Warehouse',
    'SQLEndpoint',
    'DataPipeline',
    'Report',
    'SemanticModel',
    'Reflex'
)
```

Add or remove types as needed.

### Changing Exclusions

The `vw_env_map_workspace_items` view excludes certain items. Modify these patterns:

```sql
-- Exclude auto-generated usage metrics reports
AND UPPER(d.name) NOT LIKE '%USAGE METRICS%'

-- Exclude specific sample items by name
AND d.name NOT IN (
    'Potential Outage Detection for Orders',
    'Example'
)
```

### Changing Notebook Inclusion Patterns

Only notebooks matching specific patterns are included:

```sql
OR UPPER(d.name) LIKE 'NB\_100%' ESCAPE '\'
OR UPPER(d.name) LIKE 'NB\_400%' ESCAPE '\'
```

Modify to match your notebook naming convention, or remove to exclude all notebooks.

## Authentication

The notebook supports two authentication modes:

### User Mode (Default)

```python
auth_mode = "user"
```

Uses the identity of the user running the notebook. Requires Fabric tenant administrator rights.

### Service Principal Mode

```python
auth_mode = "spn"

KEY_VAULT_NAME = "your-keyvault-name"
KEY_VAULT_URL = f"https://{KEY_VAULT_NAME}.vault.azure.net/"

TENANT_ID = notebookutils.credentials.getSecret(KEY_VAULT_URL, "aad-tenant-id")
SP_CLIENT_ID = notebookutils.credentials.getSecret(KEY_VAULT_URL, "fabric-spn-client-id")
SP_CLIENT_SECRET = notebookutils.credentials.getSecret(KEY_VAULT_URL, "fabric-spn-client-secret")
```

Required tenant settings:
- `Service principals can use Fabric APIs`
- `Service principals can access read-only admin APIs`

The SPN's security group must be added to both settings.

## Troubleshooting

| Error | Cause | Solution |
|-------|-------|----------|
| `401 Unauthorized` | Token expired or insufficient permissions | Check auth_mode and tenant admin rights |
| `403 Forbidden` | SPN not enabled in tenant settings | Enable SPN API access in Fabric admin portal |
| `429 Too Many Requests` | Rate limit exceeded | Reduce `REQUESTS_PER_MINUTE` or wait |
| Empty `vw_env_map_*` results | Naming conventions don't match | Verify workspace/connection names match expected patterns |
| NULL values in `id_uat`/`id_prod` | Artifact missing in that environment | Create the artifact or exclude from mapping |
| Warehouse creation timeout | Capacity overloaded | Retry or use existing warehouse |

## Limitations

- **Full overwrite only**: All tables are completely replaced on each run. No incremental updates.
- **Point-in-time snapshot**: Data reflects tenant state at execution time only.
- **Naming convention dependency**: Views require consistent naming to match artifacts across environments.
- **DEV is canonical**: Artifacts existing only in UAT/PROD are not captured.
- **No secrets storage**: Connection strings are stored in plain text. Use Variable Libraries for sensitive values.
- **Admin API required**: Cannot run with non-admin user accounts.

## References

- [Fabric REST API Documentation](https://learn.microsoft.com/en-us/rest/api/fabric/articles/)
- [fabric-cicd Parameterization](https://microsoft.github.io/fabric-cicd/latest/how_to/parameterization/)
- [Variable Library Integration](https://learn.microsoft.com/en-us/fabric/data-factory/variable-library-integration-with-data-pipelines)
- [Lifecycle Management of Variable Libraries](https://learn.microsoft.com/en-us/fabric/cicd/variable-library/variable-library-cicd)
- [Fabric Deployment Pipelines](https://learn.microsoft.com/en-us/fabric/cicd/deployment-pipelines/understand-the-deployment-process)
