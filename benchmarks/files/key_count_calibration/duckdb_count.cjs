const {DuckDBInstance} = require(require.resolve('@duckdb/node-api', {paths: [process.argv[2]]}))
async function main() {
    const [input, column] = process.argv.slice(3)
    if (!['stop_id','service_id'].includes(column)) throw new Error('select a GTFS input column')
    const db = await (await DuckDBInstance.create(':memory:')).connect()
    try {
        const reader = await db.runAndReadAll(`
            SELECT ${column}, count(*)::VARCHAR FROM read_csv(?, all_varchar = true, header = true)
            GROUP BY ${column} ORDER BY ${column} NULLS FIRST
        `, [input])
        const rows = reader.getRows()
        for (const [key,count] of rows) {
            process.stdout.write((key ?? '').replaceAll('"', '""') + '\t' + count + '\n')
        }
    } finally {
        db.disconnectSync()
    }
}
main().catch(error => { console.error(error); process.exitCode = 1 })
