import sys
import duckdb

with duckdb.connect(sys.argv[1], config={"threads": "2", "memory_limit": "256MB"}) as connection:
    connection.execute("""
        CREATE TABLE stop_service_counts AS
        SELECT stop_id, count(*) AS records
        FROM read_csv('/dev/stdin', header=true, delim=',', quote='"', escape='"', all_varchar=true)
        GROUP BY stop_id
    """)
    connection.execute("CHECKPOINT")
