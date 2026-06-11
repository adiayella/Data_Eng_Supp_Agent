KNOWLEDGE_BASE = [
    {
        "id": "sf_001",
        "category": "snowflake",
        "problem": "Snowflake query timeout or long-running query",
        "solution": (
            "Check query profile in Snowflake UI to identify bottlenecks. "
            "Common causes: missing clustering keys, full table scans, or warehouse too small. "
            "Use RESULT_SCAN to inspect cached results. Consider increasing warehouse size temporarily "
            "or adding a clustering key on frequently filtered columns. "
            "Use QUERY_HISTORY view to find expensive queries: "
            "SELECT * FROM TABLE(INFORMATION_SCHEMA.QUERY_HISTORY()) WHERE EXECUTION_STATUS = 'RUNNING';"
        ),
        "keywords": ["timeout", "slow query", "long running", "performance", "warehouse"],
    },
    {
        "id": "sf_002",
        "category": "snowflake",
        "problem": "Snowflake OUT_OF_MEMORY or spilling to disk",
        "solution": (
            "This happens when a query exceeds the warehouse memory. "
            "Check the query profile for 'bytes spilled to local/remote storage'. "
            "Fixes: scale up the warehouse, rewrite the query to reduce data shuffling, "
            "avoid SELECT *, push filters earlier in CTEs, or break large joins into smaller steps. "
            "For GROUP BY aggregations on high-cardinality columns, consider pre-aggregating in a staging table."
        ),
        "keywords": ["out of memory", "oom", "spill", "memory", "disk"],
    },
    {
        "id": "sf_003",
        "category": "snowflake",
        "problem": "Snowflake COPY INTO fails or skips rows",
        "solution": (
            "Check the COPY INTO output for the 'errors_seen' and 'status' columns. "
            "Use VALIDATE() function to inspect errors before loading: "
            "SELECT * FROM TABLE(VALIDATE(my_table, JOB_ID => '<job_id>')); "
            "Common causes: file format mismatch (delimiter, quotes, encoding), "
            "schema mismatch (column count/types), or corrupt files in S3/GCS. "
            "Use ON_ERROR = 'CONTINUE' to skip bad rows and investigate later."
        ),
        "keywords": ["copy into", "load", "ingest", "skip rows", "file format", "s3", "stage"],
    },
    {
        "id": "sf_004",
        "category": "snowflake",
        "problem": "Snowflake credit consumption is unexpectedly high",
        "solution": (
            "Run this to find the most expensive warehouses: "
            "SELECT WAREHOUSE_NAME, SUM(CREDITS_USED) FROM ACCOUNT_USAGE.WAREHOUSE_METERING_HISTORY "
            "WHERE START_TIME >= DATEADD(day, -7, CURRENT_DATE) GROUP BY 1 ORDER BY 2 DESC; "
            "Common causes: warehouses not auto-suspending (set AUTO_SUSPEND = 60), "
            "large warehouses for small workloads, or queries triggering cloud services layer. "
            "Enable resource monitors to alert or kill warehouses above a credit threshold."
        ),
        "keywords": ["credits", "cost", "billing", "expensive", "auto suspend", "resource monitor"],
    },
    {
        "id": "sp_001",
        "category": "spark",
        "problem": "Spark job fails with OutOfMemoryError or GC overhead limit exceeded",
        "solution": (
            "This is a driver or executor memory issue. "
            "Increase executor memory: --conf spark.executor.memory=8g "
            "and driver memory: --conf spark.driver.memory=4g. "
            "Also tune spark.memory.fraction (default 0.6) and spark.memory.storageFraction. "
            "Check for data skew — one partition much larger than others causes OOM on a single executor. "
            "Use df.repartition() or salting to redistribute skewed keys. "
            "Enable off-heap memory with spark.memory.offHeap.enabled=true for large shuffle operations."
        ),
        "keywords": ["out of memory", "oom", "gc overhead", "memory", "executor memory", "driver memory"],
    },
    {
        "id": "sp_002",
        "category": "spark",
        "problem": "Spark job is slow due to data skew",
        "solution": (
            "Data skew happens when one key has far more records than others, overloading a single executor. "
            "Diagnose: check the Spark UI Stages tab for tasks with one much longer than others. "
            "Fix 1 — Salting: add a random suffix to the skewed key before joining, then strip it. "
            "Fix 2 — Broadcast join: if one side is small (<= spark.sql.autoBroadcastJoinThreshold), "
            "use broadcast(df_small). "
            "Fix 3 — AQE: enable Adaptive Query Execution with spark.sql.adaptive.enabled=true "
            "and spark.sql.adaptive.skewJoin.enabled=true (Spark 3+)."
        ),
        "keywords": ["skew", "slow", "uneven", "partition", "join", "broadcast", "aqe"],
    },
    {
        "id": "sp_003",
        "category": "spark",
        "problem": "Spark job has too many small files or shuffle partitions",
        "solution": (
            "Too many small files slow down reads and cause excessive task overhead. "
            "After a shuffle, Spark defaults to 200 partitions (spark.sql.shuffle.partitions). "
            "Tune this based on data size: aim for 100–200 MB per partition. "
            "Use df.coalesce(n) to reduce partitions without a full shuffle, "
            "or df.repartition(n) when you need even distribution. "
            "For Delta/Iceberg tables, run OPTIMIZE to compact small files. "
            "Enable AQE to auto-coalesce: spark.sql.adaptive.coalescePartitions.enabled=true."
        ),
        "keywords": ["small files", "shuffle partitions", "coalesce", "repartition", "optimize", "too many files"],
    },
    {
        "id": "sp_004",
        "category": "spark",
        "problem": "Spark job fails with FileNotFoundException or path does not exist",
        "solution": (
            "The input path is missing, has wrong permissions, or was deleted mid-job. "
            "Verify the path exists and the Spark process has read access. "
            "For S3: check IAM roles and bucket policies. "
            "For HDFS: run hdfs dfs -ls <path> to confirm. "
            "If reading a partitioned table, ensure the partition directory exists. "
            "For streaming jobs, set spark.streaming.stopGracefullyOnShutdown=true "
            "to avoid leaving partial state that causes next-run path issues."
        ),
        "keywords": ["file not found", "path", "missing", "does not exist", "s3", "hdfs", "permission"],
    },
    {
        "id": "etl_001",
        "category": "etl",
        "problem": "ETL pipeline fails with duplicate records in the target table",
        "solution": (
            "Duplicates usually come from non-idempotent loads or missing deduplication logic. "
            "Fix 1 — Use MERGE/UPSERT instead of INSERT: match on a natural key and update existing rows. "
            "Fix 2 — Add a dedup step before loading: "
            "df.dropDuplicates(['id', 'updated_at']). "
            "Fix 3 — Make the pipeline idempotent: delete the target partition before re-inserting "
            "(DELETE FROM table WHERE date = '2024-01-01'; then INSERT). "
            "Fix 4 — Use a unique constraint or primary key enforcement on the target table."
        ),
        "keywords": ["duplicates", "duplicate records", "upsert", "merge", "idempotent", "dedup"],
    },
    {
        "id": "etl_002",
        "category": "etl",
        "problem": "ETL job fails with schema mismatch or column type errors",
        "solution": (
            "This happens when the source schema changes unexpectedly. "
            "Add schema validation at the start of the pipeline using Great Expectations or Pandera. "
            "For Spark: use an explicit schema (StructType) instead of inferSchema=True "
            "to catch mismatches early. "
            "For Snowflake targets: use COLUMN_MISMATCH_ACTION = 'REPLACE_ON_MISMATCH' in COPY INTO. "
            "Implement schema evolution handling: "
            "ALTER TABLE ... ADD COLUMN for new fields, or use schema-on-read formats like Parquet/Iceberg "
            "that support column evolution natively."
        ),
        "keywords": ["schema mismatch", "column type", "schema change", "type error", "cast", "evolution"],
    },
    {
        "id": "etl_003",
        "category": "etl",
        "problem": "ETL pipeline is slow or taking too long to complete",
        "solution": (
            "Profile the pipeline to find the bottleneck before optimizing. "
            "Common fixes: "
            "1. Parallelize extraction — fetch data in chunks using date ranges or ID ranges. "
            "2. Push transformations to the source DB (use SQL instead of Python loops). "
            "3. Use columnar formats (Parquet/ORC) instead of CSV for intermediate storage. "
            "4. Partition output by a date column to enable partition pruning on read. "
            "5. Avoid row-by-row operations — use vectorized Pandas or Spark DataFrame APIs. "
            "6. Cache intermediate results that are reused multiple times."
        ),
        "keywords": ["slow", "performance", "too long", "optimize", "speed", "bottleneck"],
    },
    {
        "id": "etl_004",
        "category": "etl",
        "problem": "ETL pipeline loses data or has missing records",
        "solution": (
            "Missing records usually come from silent filter bugs, JOIN type issues, or load failures. "
            "Debug steps: "
            "1. Count records at each stage and compare source vs target. "
            "2. Check for INNER JOINs that should be LEFT JOINs — they silently drop unmatched rows. "
            "3. Look for implicit NULL filtering in WHERE clauses (NULL != value is NULL, not FALSE). "
            "4. Verify the extraction window — off-by-one errors in date filters are common. "
            "5. Check pipeline logs for partial load errors that were swallowed. "
            "Add data reconciliation checks: assert source_count == target_count after each load."
        ),
        "keywords": ["missing data", "lost data", "missing records", "data loss", "reconciliation", "join"],
    },
]


def search_knowledge_base(query: str, top_k: int = 3) -> list[dict]:
    """Simple keyword-based search over the knowledge base."""
    query_lower = query.lower()
    scored = []

    for entry in KNOWLEDGE_BASE:
        score = 0
        # Check keywords
        for kw in entry["keywords"]:
            if kw in query_lower:
                score += 2
        # Check category mention
        if entry["category"] in query_lower:
            score += 1
        # Check problem text
        for word in query_lower.split():
            if len(word) > 3 and word in entry["problem"].lower():
                score += 1

        if score > 0:
            scored.append((score, entry))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [entry for _, entry in scored[:top_k]]
