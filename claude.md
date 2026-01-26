# Fabric Automation Projects

Microsoft Fabric workspace automation via REST API and PySpark notebooks. Single-purpose repositories with drop-in ready ipynb code.

## Code Style

### Naming Conventions

| Type | Convention |
|------|------------|
| Variables | `snake_case` |
| DataFrames | `df_<n>` |
| Views | `vw_<n>` |
| Lakehouse | `lh_<n>` |
| Warehouse | `wh_<n>` |
| Notebook | `nb_<n>` |
| Pipeline | `pl_<n>` |
| Dataflow Gen2 | `df_<n>` |

### SQL Style

```sql
SELECT
    t1.column_a
    ,t1.column_b
    ,t2.column_c
FROM primary_table t1
LEFT JOIN secondary_table t2
    ON t1.key = t2.key
WHERE t1.active = 1
```

- First SELECT column: no leading comma
- Subsequent columns: start with comma
- FROM: primary table first, then LEFT JOINs
- ON clauses: `t1.column = t2.column` format
- Default schema: `dbo`

## DataFrame Handling

- Always explicitly define schema using `StructType` and `StructField`
- Use `display(df)` instead of `df.show()`
- Limit display to 1000 rows: `display(df.limit(1000))`

```python
from pyspark.sql.types import StructType, StructField, StringType, IntegerType

schema = StructType([
    StructField("name", StringType(), True),
    StructField("guid", StringType(), True),
    StructField("item_count", IntegerType(), True),
])

df_items = spark.createDataFrame(rows, schema=schema)
display(df_items.limit(1000))
```

## Admin API Requirements

**Important:** Notebooks and READMEs that use the Fabric Admin API must include the following notice at the top:

> **Admin API Access Required**
> 
> This notebook uses the Fabric Admin API. Requirements:
> - **User mode:** The executing user must have Fabric tenant administrator rights.
> - **SPN mode:** A Fabric Administrator must enable the following tenant settings:
>   - `Service principals can use Fabric APIs` (Developer settings)
>   - `Service principals can access read-only admin APIs` (Admin API settings)
>   
>   The SPN's security group must be added to both settings.

## Authentication Pattern

All notebooks support two authentication modes. Default is `user`. Use `spn` when Service Principal ownership or automation is required.

### Configuration Block (Required in Every Notebook)

```python
# ==============================================================================
# AUTHENTICATION CONFIGURATION
# ==============================================================================

# Authentication mode: "user" for interactive, "spn" for service principal
# Use "spn" when:
#   - Items must be owned by the SPN (not a user)
#   - Running in automated/scheduled context
#   - User identity is unavailable or undesirable
auth_mode = "user"

# SPN credentials (required only when auth_mode = "spn")
# Store secrets in Azure Key Vault (recommended for production)

KEY_VAULT_NAME = "your-keyvault-name"  # e.g., "kv-fabric-prod"
KEY_VAULT_URL = f"https://{KEY_VAULT_NAME}.vault.azure.net/"

TENANT_ID = cred.getSecret(KEY_VAULT_URL, "aad-tenant-id")
SP_CLIENT_ID = cred.getSecret(KEY_VAULT_URL, "fabric-spn-client-id")
SP_CLIENT_SECRET = cred.getSecret(KEY_VAULT_URL, "fabric-spn-client-secret")

# Manual credentials (development/testing ONLY — never commit to source control)
# TENANT_ID = ""
# SP_CLIENT_ID = ""
# SP_CLIENT_SECRET = ""
```

### Authentication Helper Function

```python
def get_auth_headers() -> dict:
    """
    Acquires Fabric API bearer token based on configured auth_mode.
    
    Modes:
        "user": Uses mssparkutils.credentials.getToken() with notebook runner's identity
        "spn": Uses MSAL client credentials flow with explicit SPN credentials
    
    Returns:
        dict: Headers with Authorization bearer token and Content-Type.
    
    Raises:
        ValueError: If auth_mode is "spn" but credentials are not configured.
    """
    if auth_mode == "user":
        raw_token = mssparkutils.credentials.getToken("https://api.fabric.microsoft.com/")
        access_token = raw_token.token if hasattr(raw_token, "token") else raw_token
        log("Using user identity authentication")
    
    elif auth_mode == "spn":
        if not all([TENANT_ID, SP_CLIENT_ID, SP_CLIENT_SECRET]):
            raise ValueError(
                "SPN authentication requires TENANT_ID, SP_CLIENT_ID, and SP_CLIENT_SECRET. "
                "Configure these in the authentication section."
            )
        
        from msal import ConfidentialClientApplication
        
        app = ConfidentialClientApplication(
            client_id=SP_CLIENT_ID,
            client_credential=SP_CLIENT_SECRET,
            authority=f"https://login.microsoftonline.com/{TENANT_ID}"
        )
        
        result = app.acquire_token_for_client(
            scopes=["https://api.fabric.microsoft.com/.default"]
        )
        
        if "access_token" not in result:
            error_desc = result.get("error_description", "Unknown error")
            raise Exception(f"SPN token acquisition failed: {error_desc}")
        
        access_token = result["access_token"]
        log("Using service principal authentication")
    
    else:
        raise ValueError(f"Invalid auth_mode: {auth_mode}. Must be 'user' or 'spn'.")
    
    return {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json"
    }
```

## Logging Pattern

Include this helper in every notebook for consistent timestamped output.

```python
from datetime import datetime

def log(message: str) -> None:
    """Prints timestamped status message."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{timestamp}] {message}")
```

## API Rate Limiting

Fabric APIs enforce rate limits. Always use exponential backoff with configurable parameters.

```python
# ==============================================================================
# RATE LIMIT CONFIGURATION
# ==============================================================================

MAX_RETRIES = 6           # Maximum retry attempts on 429
BASE_DELAY_SECONDS = 2.0  # Exponential backoff: 2, 4, 8, 16, 32, 64 seconds


def api_get_with_retry(
    url: str, 
    headers: dict, 
    params: Optional[dict] = None
) -> requests.Response:
    """
    Performs GET request with exponential backoff retry on 429 (rate limit) errors.
    
    Args:
        url: API endpoint URL.
        headers: Auth headers from get_auth_headers().
        params: Optional query parameters.
    
    Returns:
        requests.Response: Successful response object.
    
    Raises:
        requests.HTTPError: If max retries exceeded or non-429 error occurs.
    """
    params = params or {}
    
    for attempt in range(MAX_RETRIES):
        resp = requests.get(url, headers=headers, params=params)
        
        if resp.status_code == 429:
            delay = BASE_DELAY_SECONDS * (2 ** attempt)
            log(f"  ⚠ Rate limited (429). Retry {attempt + 1}/{MAX_RETRIES} after {delay}s...")
            time.sleep(delay)
            continue
        
        resp.raise_for_status()
        return resp
    
    raise requests.HTTPError(f"Max retries ({MAX_RETRIES}) exceeded for {url}")
```

## API Pagination

Use `continuationToken` pattern for paginated endpoints.

```python
results = []
continuation_token = None

while True:
    params = {"continuationToken": continuation_token} if continuation_token else {}
    resp = api_get_with_retry(url, headers, params)
    payload = resp.json()
    
    results.extend(payload.get("value", []))
    
    continuation_token = payload.get("continuationToken")
    if not continuation_token:
        break
```

## Object Existence Check

Before writing to Fabric objects (Warehouse, Lakehouse), verify the target exists. Create if missing and pause to allow environment sync.

```python
def ensure_object_exists(
    headers: dict,
    workspace_id: str,
    object_name: str,
    object_type: str,
    create_func: callable
) -> None:
    """Checks if a Fabric object exists. Creates it if missing and pauses 3 seconds."""
    url = f"https://api.fabric.microsoft.com/v1/workspaces/{workspace_id}/{object_type.lower()}s"
    resp = api_get_with_retry(url, headers)
    existing = [item["displayName"] for item in resp.json().get("value", [])]
    
    if object_name not in existing:
        log(f"{object_type} '{object_name}' not found. Creating...")
        create_func(headers, object_name)
        log(f"  ✓ Successfully created {object_type} '{object_name}'")
        log("  Pausing 3 seconds for environment sync...")
        time.sleep(3)
    else:
        log(f"  ✓ {object_type} '{object_name}' exists")
```

## Execution Summary Pattern

**This is an example pattern.** Adapt to your specific use case, but follow this structure as closely as possible for consistency.

```python
def refresh_all() -> None:
    """Wrapper function demonstrating execution summary pattern."""
    start_time = time.time()
    
    # Track results
    results = {
        "workspace_items": {"status": None, "count": 0, "detail": ""},
        "tenant_connections": {"status": None, "count": 0, "detail": ""},
        "sql_endpoints": {"status": None, "count": 0, "detail": ""},
    }
    
    # Execute tasks with try/except for graceful failure
    try:
        items = refresh_workspace_items(headers)
        results["workspace_items"] = {
            "status": "success",
            "count": len(items),
            "detail": f"{len(items)} items across {workspace_count} workspaces"
        }
    except Exception as e:
        results["workspace_items"] = {"status": "failed", "count": 0, "detail": str(e)}
        log(f"  ✗ workspace_items failed: {e}")
    
    # ... repeat for other tasks ...
    
    # Print execution summary
    elapsed = time.time() - start_time
    succeeded = sum(1 for r in results.values() if r["status"] == "success")
    failed = sum(1 for r in results.values() if r["status"] == "failed")
    
    log("=" * 60)
    log("EXECUTION SUMMARY")
    log("=" * 60)
    
    for task_name, result in results.items():
        icon = "✓" if result["status"] == "success" else "✗"
        log(f"{task_name:25} {icon} {result['detail']}")
    
    log("-" * 60)
    log(f"Total: {len(results)} tasks | {succeeded} succeeded | {failed} failed | {elapsed:.1f}s elapsed")
    log("=" * 60)
```

ipynb Write Standards for Fabric Compatibility
When editing notebooks programmatically, ensure:
 - source must be a list of strings, not a single string
 - Each line except the last must end with \n
 - Preserve all metadata (especially microsoft, synapse_widget, spark_compute, dependencies)
 - Keep cell IDs intact (don't regenerate them)
 - Maintain nbformat: 4 and nbformat_minor: 5

Example correct format:
```
{
  "cell_type": "code",
  "source": [
    "line 1\n",
    "line 2\n",
    "line 3"
  ],
  "metadata": {...},
  "outputs": [],
  "execution_count": null,
  "id": "abc123..."
}
```

## README Structure

Every README should include the following, where applicable:

1. **TL;DR / Quick Start** — For experienced users
2. **Table of Contents**
3. **Why / Purpose** — Business reasoning
4. **Prerequisites**
5. **Notebooks** — Table of files with descriptions
6. **Usage** — Step-by-step with code examples
7. **Authentication** — Both user and SPN modes explained
8. **Troubleshooting** — Table of common errors
9. **Limitations**
10. **References**

### Image Placeholders

Use bold, visible placeholders:

```markdown
<!-- ============================================== -->
<!-- TODO: Add screenshot of [DESCRIPTION HERE]    -->
<!-- Recommended size: width="500"                 -->
<!-- ============================================== -->
<img src="" alt="DESCRIPTION" width="500" />
```

## Environment Assumptions

- Always Fabric notebooks (ipynb) unless specified otherwise
- Spark session exists — call `spark` directly (no need for `from pyspark.sql import SparkSession`)
- mssparkutils available — call directly without import verification
- notebookutils.credentials available for Key Vault access

## Comments & Docstrings

Medium-to-high detail. Include:
- Function purpose
- Args with types and descriptions
- Returns with type and description
- Raises if applicable
- Example usage for complex functions

## Gotchas

- Warehouse provisioning can take several minutes — 202 response means "started", not "complete"
- SPN tokens require refresh every 30 days for Warehouse access
- Some Admin APIs require separate tenant setting (`Service principals can access read-only admin APIs`)
- Items created by SPN are owned by SPN — this is intentional for production stability
