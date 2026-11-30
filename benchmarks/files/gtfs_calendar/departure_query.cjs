const {once} = require('node:events')
const {DuckDBInstance} = require(require.resolve('@duckdb/node-api', {paths: [process.argv[2]]}))

async function main() {
    const db = await (await DuckDBInstance.create(process.argv[3], {access_mode: 'READ_ONLY'})).connect()
    const departures = await db.stream(`
        SELECT trip_id, stop_sequence::VARCHAR, stop_id,
            date::DATE::VARCHAR,
            CASE WHEN epoch_us(t_departure) % 1000000 = 0
                 THEN (epoch_us(t_departure) // 1000000)::VARCHAR
                 ELSE 'fractional_us:' || epoch_us(t_departure)::VARCHAR END
        FROM arrivals_departures AS d
        WHERE t_departure IS NOT NULL AND coalesce(pickup_type::VARCHAR, 'regular') = 'regular'
        ORDER BY encode(trip_id), d.stop_sequence, date
    `)
    for await (const rows of departures.yieldRows()) {
        if (!process.stdout.write(rows.map(row => row.join('\t') + '\n').join(''))) {
            await once(process.stdout, 'drain')
        }
    }
    db.disconnectSync()
}

main().catch(error => { console.error(error); process.exitCode = 1 })
