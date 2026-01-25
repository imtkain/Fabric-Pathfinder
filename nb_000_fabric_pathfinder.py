# Fabric API Inventory Notebook
# ============================================================
# Collects tenant-wide inventory data from Microsoft Fabric via REST APIs
# and writes to a Synapse Data Warehouse.
#
# Tables produced:
#   - wh_integration.dbo.workspace_items
#   - wh_integration.dbo.tenant_connections
#   - wh_integration.dbo.sql_endpoint_connections
#   - wh_integration.dbo.item_schedules
#   - wh_integration.dbo.workspace_role_assignments
#   - wh_integration.dbo.capacities
#   - wh_integration.dbo.gateways
#   - wh_integration.dbo.workspace_git_connections
# ============================================================

# -----------------------------
# IMPORTS
# -----------------------------
import requests
import time
import msal
from datetime import datetime
from pyspark.sql.types import StructType, StructField, StringType, BooleanType, IntegerType
from typing import Optional


# -----------------------------
# CONFIGURATION
# -----------------------------
# Authentication mode: "user" for notebook identity, "spn" for service principal
auth_mode = "user"

# Service principal credentials (only used if auth_mode = "spn")
tenant_id = "<your-tenant-id>"
client_id = "<your-client-id>"
client_secret = "<your-client-secret>"


# -----------------------------
# LOGGING
# -----------------------------
def log(message: str) -> None:
    """Prints a timestamped log message."""
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {message}")


# -----------------------------
# AUTHENTICATION
# -----------------------------
def get_auth_headers() -> dict:
    """
    Acquires an access token for the Fabric API and returns auth headers.
    
    Uses mssparkutils for user identity or MSAL for service principal,
    depending on auth_mode configuration.
    
    Returns:
        dict: Headers with Bearer token for API calls.
    """
    if auth_mode == "user":
        log("  Using user identity authentication")
        token = mssparkutils.credentials.getToken("https://api.fabric.microsoft.com")
    else:
        log("  Using service principal authentication")
        authority = f"https://login.microsoftonline.com/{tenant_id}"
        app = msal.ConfidentialClientApplication(
            client_id,
            authority=authority,
            client_credential=client_secret
        )
        result = app.acquire_token_for_client(scopes=["https://api.fabric.microsoft.com/.default"])
        if "access_token" not in result:
            raise Exception(f"Failed to acquire token: {result.get('error_description')}")
        token = result["access_token"]
    
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json"
    }


# -----------------------------
# API HELPER
# -----------------------------
def api_get_with_retry(url: str, headers: dict, params: dict = None, max_retries: int = 6) -> requests.Response:
    """
    Makes a GET request with exponential backoff retry for rate limits (429).
    
    Args:
        url: Full API URL.
        headers: Auth headers from get_auth_headers().
        params: Optional query parameters.
        max_retries: Maximum retry attempts for 429 errors.
    
    Returns:
        requests.Response: Successful response object.
    
    Raises:
        requests.HTTPError: If request fails after retries.
    """
    for attempt in range(max_retries):
        resp = requests.get(url, headers=headers, params=params)
        
        if resp.status_code == 429:
            wait_time = 2 ** attempt
            log(f"  ⚠ Rate limited (429). Retry {attempt + 1}/{max_retries} after {wait_time}s...")
            time.sleep(wait_time)
            continue
        
        resp.raise_for_status()
        return resp
    
    # Final attempt
    resp = requests.get(url, headers=headers, params=params)
    resp.raise_for_status()
    return resp


# -----------------------------
# FETCH FUNCTIONS
# -----------------------------
def fetch_all_items(headers: dict) -> list:
    """
    Fetches all Fabric/Power BI items from the Admin API.
    Uses GET /v1/admin/items (paginated, 10k per page).
    Filters out items with null workspaceId.
    
    Args:
        headers: Auth headers from get_auth_headers().
    
    Returns:
        list[dict]: List of item dicts with normalized keys.
    """
    log("Fetching all items from admin API...")
    
    items = []
    url = "https://api.fabric.microsoft.com/v1/admin/items"
    page = 0
    
    while url:
        page += 1
        resp = api_get_with_retry(url, headers)
        data = resp.json()
        
        page_items = data.get("itemEntities", [])
        log(f"  ... page {page}: {len(page_items)} items")
        
        for entity in page_items:
            # Skip items with null workspaceId
            if not entity.get("workspaceId"):
                continue
            
            creator = entity.get("creatorPrincipal") or {}
            user_details = creator.get("userDetails") or {}
            
            items.append({
                "guid": entity.get("id"),
                "name": entity.get("name"),
                "type": entity.get("type"),
                "description": entity.get("description"),
                "state": entity.get("state"),
                "last_updated_date": entity.get("lastUpdatedDate"),
                "workspace_id": entity.get("workspaceId"),
                "capacity_id": entity.get("capacityId"),
                "creator_id": creator.get("id"),
                "creator_name": creator.get("displayName"),
                "creator_type": creator.get("type"),
                "creator_upn": user_details.get("userPrincipalName"),
            })
        
        # Handle pagination
        continuation_token = data.get("continuationToken")
        if continuation_token:
            url = f"https://api.fabric.microsoft.com/v1/admin/items?continuationToken={continuation_token}"
        else:
            url = None
    
    log(f"  ✓ Fetched {len(items)} total items ({page} pages)")
    return items


def fetch_all_workspaces(headers: dict) -> dict:
    """
    Fetches all workspaces and returns a lookup dict.
    Uses GET /v1/workspaces (paginated).
    
    Args:
        headers: Auth headers from get_auth_headers().
    
    Returns:
        dict: Mapping of workspace_id -> workspace_name.
    """
    log("Fetching all workspaces...")
    
    workspaces = {}
    url = "https://api.fabric.microsoft.com/v1/workspaces"
    page = 0
    
    while url:
        page += 1
        resp = api_get_with_retry(url, headers)
        data = resp.json()
        
        for ws in data.get("value", []):
            workspaces[ws.get("id")] = ws.get("displayName")
        
        # Handle pagination
        continuation_token = data.get("continuationToken")
        if continuation_token:
            url = f"https://api.fabric.microsoft.com/v1/workspaces?continuationToken={continuation_token}"
        else:
            url = None
    
    log(f"  ✓ Fetched {len(workspaces)} workspaces ({page} pages)")
    return workspaces


def fetch_tenant_connections(headers: dict) -> list:
    """
    Fetches all tenant-level connections.
    Uses GET /v1/connections (paginated).
    
    Args:
        headers: Auth headers from get_auth_headers().
    
    Returns:
        list[dict]: List of connection dicts.
    """
    log("Fetching tenant connections...")
    
    connections = []
    url = "https://api.fabric.microsoft.com/v1/connections"
    page = 0
    
    while url:
        page += 1
        resp = api_get_with_retry(url, headers)
        data = resp.json()
        
        for conn in data.get("value", []):
            connections.append({
                "connection_id": conn.get("id"),
                "display_name": conn.get("displayName"),
                "connection_type": conn.get("connectionType"),
                "connectivity_type": conn.get("connectivityType"),
                "gateway_id": conn.get("gatewayId"),
                "credential_type": conn.get("credentialType"),
                "single_sign_on_type": conn.get("singleSignOnType"),
                "connection_encryption": conn.get("connectionEncryption"),
            })
        
        # Handle pagination
        continuation_token = data.get("continuationToken")
        if continuation_token:
            url = f"https://api.fabric.microsoft.com/v1/connections?continuationToken={continuation_token}"
        else:
            url = None
    
    log(f"  ✓ Fetched {len(connections)} connections ({page} pages)")
    return connections


def fetch_item_schedules(headers: dict, items: list) -> list:
    """
    Fetches schedules for all schedulable items (Dataflow, SemanticModel).
    DataPipeline schedules are NOT supported via API.
    
    Args:
        headers: Auth headers from get_auth_headers().
        items: List of item dicts from fetch_all_items().
    
    Returns:
        list[dict]: List of schedule dicts with parent item metadata.
    """
    log("Fetching item schedules...")
    
    # Map item types to their jobType values
    job_type_map = {
        "Dataflow": "DefaultJob",
        "SemanticModel": "DefaultJob",
        # "DataPipeline": "Pipeline",  # NOT SUPPORTED via API
    }
    
    schedulable_items = [
        item for item in items
        if item.get("type") in job_type_map
    ]
    log(f"  Found {len(schedulable_items)} schedulable items (excluding DataPipelines)")
    
    schedules = []
    
    for i, item in enumerate(schedulable_items, 1):
        job_type = job_type_map.get(item.get("type"))
        url = (
            f"https://api.fabric.microsoft.com/v1/workspaces/{item['workspace_id']}"
            f"/items/{item['guid']}/jobs/{job_type}/schedules"
        )
        
        try:
            resp = api_get_with_retry(url, headers)
            payload = resp.json()
            
            for sched in payload.get("value", []):
                config = sched.get("configuration") or {}
                owner = sched.get("owner") or {}
                
                schedules.append({
                    "schedule_id": sched.get("id"),
                    "item_id": item.get("guid"),
                    "item_name": item.get("name"),
                    "item_type": item.get("type"),
                    "workspace_id": item.get("workspace_id"),
                    "enabled": sched.get("enabled"),
                    "created_datetime": sched.get("createdDateTime"),
                    "start_datetime": config.get("startDateTime"),
                    "end_datetime": config.get("endDateTime"),
                    "timezone": config.get("localTimeZoneId"),
                    "schedule_type": config.get("type"),
                    "interval": config.get("interval"),
                    "owner_id": owner.get("id"),
                    "owner_type": owner.get("type"),
                })
        except requests.HTTPError:
            # Item may not have schedules or endpoint not supported
            pass
        
        if i % 25 == 0 or i == len(schedulable_items):
            log(f"  ... processed {i}/{len(schedulable_items)} items ({len(schedules)} schedules found)")
    
    log(f"  ✓ Fetched {len(schedules)} total schedules")
    return schedules


def fetch_workspace_role_assignments(headers: dict, workspace_lookup: dict) -> list:
    """
    Fetches role assignments for all workspaces.
    Uses GET /v1/workspaces/{workspaceId}/roleAssignments (paginated per workspace).
    
    Args:
        headers: Auth headers from get_auth_headers().
        workspace_lookup: dict mapping workspace_id -> workspace_name
    
    Returns:
        List of dicts with role assignment details.
    """
    results = []
    workspace_ids = list(workspace_lookup.keys())
    total = len(workspace_ids)
    
    for idx, ws_id in enumerate(workspace_ids):
        if (idx + 1) % 25 == 0:
            log(f"Processing role assignments: {idx + 1}/{total} workspaces")
        
        url = f"https://api.fabric.microsoft.com/v1/workspaces/{ws_id}/roleAssignments"
        
        try:
            while url:
                resp = api_get_with_retry(url, headers)
                data = resp.json()
                
                for assignment in data.get("value", []):
                    principal = assignment.get("principal") or {}
                    user_details = principal.get("userDetails") or {}
                    spn_details = principal.get("servicePrincipalDetails") or {}
                    
                    results.append({
                        "workspace_id": ws_id,
                        "workspace_name": workspace_lookup.get(ws_id),
                        "assignment_id": assignment.get("id"),
                        "principal_id": principal.get("id"),
                        "principal_display_name": principal.get("displayName"),
                        "principal_type": principal.get("type"),
                        "principal_upn": user_details.get("userPrincipalName"),
                        "aad_app_id": spn_details.get("aadAppId"),
                        "role": assignment.get("role")
                    })
                
                # Handle pagination
                continuation_token = data.get("continuationToken")
                if continuation_token:
                    url = f"https://api.fabric.microsoft.com/v1/workspaces/{ws_id}/roleAssignments?continuationToken={continuation_token}"
                else:
                    url = None
        
        except Exception as e:
            log(f"Error fetching role assignments for workspace {ws_id}: {e}")
            continue
    
    log(f"Fetched {len(results)} role assignments from {total} workspaces")
    return results


def fetch_all_capacities(headers: dict) -> list:
    """
    Fetches all Fabric capacities.
    Uses GET /v1/capacities (paginated).
    
    Args:
        headers: Auth headers from get_auth_headers().
    
    Returns:
        List of dicts with capacity details.
    """
    results = []
    url = "https://api.fabric.microsoft.com/v1/capacities"
    
    while url:
        resp = api_get_with_retry(url, headers)
        data = resp.json()
        
        for capacity in data.get("value", []):
            results.append({
                "capacity_id": capacity.get("id"),
                "display_name": capacity.get("displayName"),
                "sku": capacity.get("sku"),
                "region": capacity.get("region"),
                "state": capacity.get("state")
            })
        
        # Handle pagination
        continuation_token = data.get("continuationToken")
        if continuation_token:
            url = f"https://api.fabric.microsoft.com/v1/capacities?continuationToken={continuation_token}"
        else:
            url = None
    
    log(f"Fetched {len(results)} capacities")
    return results


def fetch_all_gateways(headers: dict) -> list:
    """
    Fetches all gateways (On-premises, Personal, VNet).
    Uses GET /v1/gateways (paginated).
    
    Args:
        headers: Auth headers from get_auth_headers().
    
    Returns:
        List of dicts with gateway details.
    """
    results = []
    url = "https://api.fabric.microsoft.com/v1/gateways"
    
    while url:
        resp = api_get_with_retry(url, headers)
        data = resp.json()
        
        for gw in data.get("value", []):
            results.append({
                "gateway_id": gw.get("id"),
                "display_name": gw.get("displayName"),
                "type": gw.get("type"),
                "version": gw.get("version"),
                "number_of_members": gw.get("numberOfMemberGateways"),
                "load_balancing_setting": gw.get("loadBalancingSetting"),
                "allow_cloud_connection_refresh": gw.get("allowCloudConnectionRefresh"),
                "allow_custom_connectors": gw.get("allowCustomConnectors"),
                "capacity_id": gw.get("capacityId")
            })
        
        # Handle pagination
        continuation_token = data.get("continuationToken")
        if continuation_token:
            url = f"https://api.fabric.microsoft.com/v1/gateways?continuationToken={continuation_token}"
        else:
            url = None
    
    log(f"Fetched {len(results)} gateways")
    return results


def fetch_git_connections(headers: dict) -> list:
    """
    Fetches all Git-connected workspaces via Admin API.
    Uses GET /v1/admin/workspaces/discoverGitConnections (paginated).
    Rate limit: 25 req/min.
    
    Args:
        headers: Auth headers from get_auth_headers().
    
    Returns:
        List of dicts with workspace_id and git provider details.
    """
    results = []
    url = "https://api.fabric.microsoft.com/v1/admin/workspaces/discoverGitConnections"
    
    while url:
        resp = api_get_with_retry(url, headers)
        data = resp.json()
        
        for conn in data.get("value", []):
            provider = conn.get("gitProviderDetails") or {}
            results.append({
                "workspace_id": conn.get("workspaceId"),
                "git_provider_type": provider.get("gitProviderType"),
                # ADO uses organizationName, GitHub uses ownerName
                "organization_or_owner": provider.get("organizationName") or provider.get("ownerName"),
                "project_name": provider.get("projectName"),  # ADO only
                "repository_name": provider.get("repositoryName"),
                "branch_name": provider.get("branchName"),
                "directory_name": provider.get("directoryName")
            })
        
        # Handle pagination
        continuation_token = data.get("continuationToken")
        if continuation_token:
            url = f"https://api.fabric.microsoft.com/v1/admin/workspaces/discoverGitConnections?continuationToken={continuation_token}"
        else:
            url = None
    
    log(f"Fetched {len(results)} Git connections")
    return results


# -----------------------------
# REFRESH FUNCTIONS
# -----------------------------
def refresh_workspace_items(headers: dict, items: Optional[list] = None) -> None:
    """
    Refreshes the workspace_items table with all Fabric/Power BI items.
    
    Writes results to wh_integration.dbo.workspace_items.
    
    Args:
        headers: Auth headers from get_auth_headers().
        items: Optional pre-fetched items list to avoid duplicate API calls.
    """
    log("=" * 60)
    log("REFRESH: workspace_items")
    log("=" * 60)
    
    # Fetch all items from admin API if not provided
    if items is None:
        items = fetch_all_items(headers)
    else:
        log(f"Using pre-fetched items ({len(items)} items)")
    
    # Get distinct workspace IDs to resolve names
    workspace_ids = list(set(item["workspace_id"] for item in items if item.get("workspace_id")))
    log(f"Resolving names for {len(workspace_ids)} distinct workspaces...")
    
    # Resolve workspace names
    workspace_names = {}
    for i, ws_id in enumerate(workspace_ids, 1):
        try:
            url = f"https://api.fabric.microsoft.com/v1/workspaces/{ws_id}"
            resp = api_get_with_retry(url, headers)
            data = resp.json()
            workspace_names[ws_id] = data.get("displayName", "Unknown")
        except requests.HTTPError:
            workspace_names[ws_id] = "Unknown"
        
        if i % 50 == 0 or i == len(workspace_ids):
            log(f"  ... resolved {i}/{len(workspace_ids)} workspaces")
    
    # Define output schema
    schema = StructType([
        StructField("guid", StringType(), True),
        StructField("name", StringType(), True),
        StructField("type", StringType(), True),
        StructField("description", StringType(), True),
        StructField("state", StringType(), True),
        StructField("last_updated_date", StringType(), True),
        StructField("workspace_id", StringType(), True),
        StructField("workspace_name", StringType(), True),
        StructField("capacity_id", StringType(), True),
        StructField("creator_id", StringType(), True),
        StructField("creator_name", StringType(), True),
        StructField("creator_type", StringType(), True),
        StructField("creator_upn", StringType(), True),
    ])
    
    # Build row tuples
    rows = [
        (
            item.get("guid"),
            item.get("name"),
            item.get("type"),
            item.get("description"),
            item.get("state"),
            item.get("last_updated_date"),
            item.get("workspace_id"),
            workspace_names.get(item.get("workspace_id"), "Unknown"),
            item.get("capacity_id"),
            item.get("creator_id"),
            item.get("creator_name"),
            item.get("creator_type"),
            item.get("creator_upn"),
        )
        for item in items
    ]
    
    # Create DataFrame and write to warehouse
    log(f"Writing {len(rows)} rows to wh_integration.dbo.workspace_items...")
    df_workspace_items = spark.createDataFrame(rows, schema=schema)
    df_workspace_items.write.mode("overwrite").synapsesql("wh_integration.dbo.workspace_items")
    log("  ✓ Write complete")


def refresh_tenant_connections(headers: dict) -> None:
    """
    Refreshes the tenant_connections table with all connections.
    
    Writes results to wh_integration.dbo.tenant_connections.
    
    Args:
        headers: Auth headers from get_auth_headers().
    """
    log("=" * 60)
    log("REFRESH: tenant_connections")
    log("=" * 60)
    
    # Fetch all connections
    connections = fetch_tenant_connections(headers)
    
    # Define output schema
    schema = StructType([
        StructField("connection_id", StringType(), True),
        StructField("display_name", StringType(), True),
        StructField("connection_type", StringType(), True),
        StructField("connectivity_type", StringType(), True),
        StructField("gateway_id", StringType(), True),
        StructField("credential_type", StringType(), True),
        StructField("single_sign_on_type", StringType(), True),
        StructField("connection_encryption", StringType(), True),
    ])
    
    # Build row tuples
    rows = [
        (
            conn.get("connection_id"),
            conn.get("display_name"),
            conn.get("connection_type"),
            conn.get("connectivity_type"),
            conn.get("gateway_id"),
            conn.get("credential_type"),
            conn.get("single_sign_on_type"),
            conn.get("connection_encryption"),
        )
        for conn in connections
    ]
    
    # Create DataFrame and write to warehouse
    log(f"Writing {len(rows)} rows to wh_integration.dbo.tenant_connections...")
    df_tenant_connections = spark.createDataFrame(rows, schema=schema)
    df_tenant_connections.write.mode("overwrite").synapsesql("wh_integration.dbo.tenant_connections")
    log("  ✓ Write complete")


def refresh_sql_endpoint_connections(headers: dict, workspace_name_filter: str = "Data", items: Optional[list] = None) -> None:
    """
    Refreshes the sql_endpoint_connections table with Warehouse/Lakehouse SQL endpoints.
    
    Fetches SQL connection strings for Warehouses and Lakehouses in workspaces
    matching the name filter.
    
    Writes results to wh_integration.dbo.sql_endpoint_connections.
    
    Args:
        headers: Auth headers from get_auth_headers().
        workspace_name_filter: Substring filter for workspace names.
        items: Optional pre-fetched items list to avoid duplicate API calls.
    """
    log("=" * 60)
    log("REFRESH: sql_endpoint_connections")
    log("=" * 60)
    
    # Fetch workspaces matching filter
    log(f"Fetching workspaces (filter: '{workspace_name_filter}')...")
    url = "https://api.fabric.microsoft.com/v1/workspaces"
    filtered_workspaces = {}
    page = 0
    
    while url:
        page += 1
        resp = api_get_with_retry(url, headers)
        data = resp.json()
        
        for ws in data.get("value", []):
            if workspace_name_filter in ws.get("displayName", ""):
                filtered_workspaces[ws.get("id")] = ws.get("displayName")
        
        continuation_token = data.get("continuationToken")
        if continuation_token:
            url = f"https://api.fabric.microsoft.com/v1/workspaces?continuationToken={continuation_token}"
        else:
            url = None
    
    log(f"  ✓ Fetched {len(filtered_workspaces)} workspaces ({page} pages)")
    
    # Get items if not provided
    if items is None:
        items = fetch_all_items(headers)
    else:
        log(f"Using pre-fetched items ({len(items)} items)")
    
    # Filter to Warehouse/Lakehouse in filtered workspaces
    target_items = [
        item for item in items
        if item.get("type") in ("Warehouse", "Lakehouse")
        and item.get("workspace_id") in filtered_workspaces
    ]
    log(f"Found {len(target_items)} Warehouse/Lakehouse items in filtered workspaces")
    
    # Resolve SQL connection strings
    log("Resolving SQL connection strings...")
    results = []
    valid_count = 0
    null_count = 0
    
    for i, item in enumerate(target_items, 1):
        item_type = item.get("type").lower() + "s"  # warehouse -> warehouses, lakehouse -> lakehouses
        url = f"https://api.fabric.microsoft.com/v1/workspaces/{item['workspace_id']}/{item_type}/{item['guid']}"
        
        try:
            resp = api_get_with_retry(url, headers)
            data = resp.json()
            properties = data.get("properties") or {}
            conn_string = properties.get("connectionString")
            
            if conn_string:
                valid_count += 1
                results.append({
                    "item_id": item.get("guid"),
                    "item_name": item.get("name"),
                    "item_type": item.get("type"),
                    "workspace_id": item.get("workspace_id"),
                    "workspace_name": filtered_workspaces.get(item.get("workspace_id")),
                    "connection_string": conn_string,
                })
            else:
                null_count += 1
        except requests.HTTPError:
            null_count += 1
        
        if i % 10 == 0 or i == len(target_items):
            log(f"  ... processed {i}/{len(target_items)} items ({valid_count} valid, {null_count} null)")
    
    # Define output schema
    schema = StructType([
        StructField("item_id", StringType(), True),
        StructField("item_name", StringType(), True),
        StructField("item_type", StringType(), True),
        StructField("workspace_id", StringType(), True),
        StructField("workspace_name", StringType(), True),
        StructField("connection_string", StringType(), True),
    ])
    
    # Build row tuples
    rows = [
        (
            r.get("item_id"),
            r.get("item_name"),
            r.get("item_type"),
            r.get("workspace_id"),
            r.get("workspace_name"),
            r.get("connection_string"),
        )
        for r in results
    ]
    
    # Create DataFrame and write to warehouse
    log(f"Writing {len(rows)} rows to wh_integration.dbo.sql_endpoint_connections...")
    df_sql_endpoints = spark.createDataFrame(rows, schema=schema)
    df_sql_endpoints.write.mode("overwrite").synapsesql("wh_integration.dbo.sql_endpoint_connections")
    log("  ✓ Write complete")


def refresh_item_schedules(headers: dict, items: Optional[list] = None) -> None:
    """
    Refreshes the item_schedules table with schedule metadata for all schedulable items.
    
    Fetches schedules via Job Scheduler API for supported item types (Dataflow, SemanticModel).
    DataPipeline schedules are NOT supported via API.
    
    Writes results to wh_integration.dbo.item_schedules.
    
    Args:
        headers: Auth headers from get_auth_headers().
        items: Optional pre-fetched items list to avoid duplicate API calls.
    """
    log("=" * 60)
    log("REFRESH: item_schedules")
    log("=" * 60)
    
    # Fetch all items from admin API if not provided
    if items is None:
        items = fetch_all_items(headers)
    else:
        log(f"Using pre-fetched items ({len(items)} items)")
    
    # Fetch schedules for all schedulable items
    schedules = fetch_item_schedules(headers, items)
    
    # Define output schema
    schema = StructType([
        StructField("schedule_id", StringType(), True),
        StructField("item_id", StringType(), True),
        StructField("item_name", StringType(), True),
        StructField("item_type", StringType(), True),
        StructField("workspace_id", StringType(), True),
        StructField("enabled", BooleanType(), True),
        StructField("created_datetime", StringType(), True),
        StructField("start_datetime", StringType(), True),
        StructField("end_datetime", StringType(), True),
        StructField("timezone", StringType(), True),
        StructField("schedule_type", StringType(), True),
        StructField("interval", IntegerType(), True),
        StructField("owner_id", StringType(), True),
        StructField("owner_type", StringType(), True),
    ])
    
    # Build row tuples
    rows = [
        (
            sched.get("schedule_id"),
            sched.get("item_id"),
            sched.get("item_name"),
            sched.get("item_type"),
            sched.get("workspace_id"),
            sched.get("enabled"),
            sched.get("created_datetime"),
            sched.get("start_datetime"),
            sched.get("end_datetime"),
            sched.get("timezone"),
            sched.get("schedule_type"),
            sched.get("interval"),
            sched.get("owner_id"),
            sched.get("owner_type"),
        )
        for sched in schedules
    ]
    
    # Create DataFrame and write to warehouse
    log(f"Writing {len(rows)} rows to wh_integration.dbo.item_schedules...")
    df_item_schedules = spark.createDataFrame(rows, schema=schema)
    df_item_schedules.write.mode("overwrite").synapsesql("wh_integration.dbo.item_schedules")
    log("  ✓ Write complete")


def refresh_workspace_role_assignments(headers: dict, workspace_lookup: dict) -> None:
    """
    Refreshes workspace_role_assignments table.
    
    Args:
        headers: Auth headers from get_auth_headers().
        workspace_lookup: dict mapping workspace_id -> workspace_name
    """
    log("=" * 60)
    log("REFRESH: workspace_role_assignments")
    log("=" * 60)
    
    role_assignments = fetch_workspace_role_assignments(headers, workspace_lookup)
    
    if not role_assignments:
        log("No role assignments found, skipping write")
        return
    
    schema = StructType([
        StructField("workspace_id", StringType(), True),
        StructField("workspace_name", StringType(), True),
        StructField("assignment_id", StringType(), True),
        StructField("principal_id", StringType(), True),
        StructField("principal_display_name", StringType(), True),
        StructField("principal_type", StringType(), True),
        StructField("principal_upn", StringType(), True),
        StructField("aad_app_id", StringType(), True),
        StructField("role", StringType(), True)
    ])
    
    rows = [
        (
            r["workspace_id"],
            r["workspace_name"],
            r["assignment_id"],
            r["principal_id"],
            r["principal_display_name"],
            r["principal_type"],
            r["principal_upn"],
            r["aad_app_id"],
            r["role"]
        )
        for r in role_assignments
    ]
    
    log(f"Writing {len(rows)} rows to wh_integration.dbo.workspace_role_assignments...")
    df = spark.createDataFrame(rows, schema)
    df.write.mode("overwrite").synapsesql("wh_integration.dbo.workspace_role_assignments")
    log("  ✓ Write complete")


def refresh_capacities(headers: dict) -> None:
    """
    Refreshes capacities table.
    
    Args:
        headers: Auth headers from get_auth_headers().
    """
    log("=" * 60)
    log("REFRESH: capacities")
    log("=" * 60)
    
    capacities = fetch_all_capacities(headers)
    
    if not capacities:
        log("No capacities found, skipping write")
        return
    
    schema = StructType([
        StructField("capacity_id", StringType(), True),
        StructField("display_name", StringType(), True),
        StructField("sku", StringType(), True),
        StructField("region", StringType(), True),
        StructField("state", StringType(), True)
    ])
    
    rows = [
        (
            c["capacity_id"],
            c["display_name"],
            c["sku"],
            c["region"],
            c["state"]
        )
        for c in capacities
    ]
    
    log(f"Writing {len(rows)} rows to wh_integration.dbo.capacities...")
    df = spark.createDataFrame(rows, schema)
    df.write.mode("overwrite").synapsesql("wh_integration.dbo.capacities")
    log("  ✓ Write complete")


def refresh_gateways(headers: dict) -> None:
    """
    Refreshes gateways table.
    
    Args:
        headers: Auth headers from get_auth_headers().
    """
    log("=" * 60)
    log("REFRESH: gateways")
    log("=" * 60)
    
    gateways = fetch_all_gateways(headers)
    
    if not gateways:
        log("No gateways found, skipping write")
        return
    
    schema = StructType([
        StructField("gateway_id", StringType(), True),
        StructField("display_name", StringType(), True),
        StructField("type", StringType(), True),
        StructField("version", StringType(), True),
        StructField("number_of_members", IntegerType(), True),
        StructField("load_balancing_setting", StringType(), True),
        StructField("allow_cloud_connection_refresh", BooleanType(), True),
        StructField("allow_custom_connectors", BooleanType(), True),
        StructField("capacity_id", StringType(), True)
    ])
    
    rows = [
        (
            g["gateway_id"],
            g["display_name"],
            g["type"],
            g["version"],
            g["number_of_members"],
            g["load_balancing_setting"],
            g["allow_cloud_connection_refresh"],
            g["allow_custom_connectors"],
            g["capacity_id"]
        )
        for g in gateways
    ]
    
    log(f"Writing {len(rows)} rows to wh_integration.dbo.gateways...")
    df = spark.createDataFrame(rows, schema)
    df.write.mode("overwrite").synapsesql("wh_integration.dbo.gateways")
    log("  ✓ Write complete")


def refresh_workspace_git_connections(headers: dict, workspace_lookup: dict) -> None:
    """
    Refreshes workspace_git_connections table.
    Fetches connected workspaces via Admin API, then LEFT JOINs
    with workspace_lookup to include disconnected workspaces.
    
    Args:
        headers: Auth headers from get_auth_headers().
        workspace_lookup: dict mapping workspace_id -> workspace_name
    """
    log("=" * 60)
    log("REFRESH: workspace_git_connections")
    log("=" * 60)
    
    # Fetch connected workspaces
    git_connections = fetch_git_connections(headers)
    connected_ids = {conn["workspace_id"] for conn in git_connections}
    
    # Build rows: connected workspaces
    rows = []
    for conn in git_connections:
        ws_id = conn["workspace_id"]
        rows.append((
            ws_id,
            workspace_lookup.get(ws_id, "Unknown"),
            True,  # is_connected
            conn["git_provider_type"],
            conn["organization_or_owner"],
            conn["project_name"],
            conn["repository_name"],
            conn["branch_name"],
            conn["directory_name"]
        ))
    
    # Add disconnected workspaces
    for ws_id, ws_name in workspace_lookup.items():
        if ws_id not in connected_ids:
            rows.append((
                ws_id,
                ws_name,
                False,  # is_connected
                None,
                None,
                None,
                None,
                None,
                None
            ))
    
    schema = StructType([
        StructField("workspace_id", StringType(), True),
        StructField("workspace_name", StringType(), True),
        StructField("is_connected", BooleanType(), True),
        StructField("git_provider_type", StringType(), True),
        StructField("organization_or_owner", StringType(), True),
        StructField("project_name", StringType(), True),
        StructField("repository_name", StringType(), True),
        StructField("branch_name", StringType(), True),
        StructField("directory_name", StringType(), True)
    ])
    
    log(f"Writing {len(rows)} rows to wh_integration.dbo.workspace_git_connections...")
    df = spark.createDataFrame(rows, schema)
    df.write.mode("overwrite").synapsesql("wh_integration.dbo.workspace_git_connections")
    
    connected_count = len(git_connections)
    log(f"  ✓ Write complete ({connected_count} connected, {len(rows) - connected_count} disconnected)")


# -----------------------------
# MAIN WRAPPER
# -----------------------------
def refresh_all(workspace_name_filter: str = "Data") -> None:
    """
    Refreshes all Fabric inventory tables in a single execution.
    
    Acquires a single auth token, fetches items once (reused across functions),
    and refreshes:
    - wh_integration.dbo.workspace_items
    - wh_integration.dbo.tenant_connections
    - wh_integration.dbo.sql_endpoint_connections
    - wh_integration.dbo.item_schedules
    - wh_integration.dbo.workspace_role_assignments
    - wh_integration.dbo.capacities
    - wh_integration.dbo.gateways
    - wh_integration.dbo.workspace_git_connections
    
    Args:
        workspace_name_filter: Substring filter for sql_endpoint_connections
                               workspace names. Default "Data".
    """
    start_time = time.time()
    
    log("=" * 60)
    log("FABRIC API INVENTORY - FULL REFRESH")
    log("=" * 60)
    
    # Single token acquisition for all operations
    log("Acquiring auth token...")
    headers = get_auth_headers()
    log("  ✓ Token acquired")
    
    # Fetch reusable data once
    items = fetch_all_items(headers)
    workspace_lookup = fetch_all_workspaces(headers)
    
    # Refresh each table
    refresh_workspace_items(headers, items=items)
    refresh_tenant_connections(headers)
    refresh_sql_endpoint_connections(headers, workspace_name_filter=workspace_name_filter, items=items)
    refresh_item_schedules(headers, items=items)
    refresh_workspace_role_assignments(headers, workspace_lookup)
    refresh_capacities(headers)
    refresh_gateways(headers)
    refresh_workspace_git_connections(headers, workspace_lookup)

    # Summary
    elapsed = time.time() - start_time
    log("=" * 60)
    log(f"COMPLETE - Total time: {elapsed:.1f}s")
    log("=" * 60)


# -----------------------------
# EXECUTION
# -----------------------------
# Uncomment to run:
# refresh_all()
