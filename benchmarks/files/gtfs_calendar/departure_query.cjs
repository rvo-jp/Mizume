const {join} = require('node:path')
const {once} = require('node:events')
const {readFileSync, unlinkSync, writeFileSync} = require('node:fs')
const {DuckDBInstance} = require(require.resolve('@duckdb/node-api', {paths: [process.argv[2]]}))

const MAX_SORT_BYTES = 512 * 1024 ** 2
const PEAK_METRICS = ['system_peak_temp_dir_size', 'system_peak_buffer_memory']
const INVALID_ID_CHAR = /[^ -~]/

async function main() {
    const [database, work] = process.argv.slice(3)
    const db = await (await DuckDBInstance.create(database, {
        access_mode: 'READ_ONLY',
        temp_directory: join(work, 'sort'),
        max_temp_directory_size: MAX_SORT_BYTES.toString() + 'B',
        memory_limit: '2GiB',
        threads: '2',
    })).connect()
    // Sort one trip-ID range at a time. The first and last ranges are open
    // on their outer edge so a new ID in the view cannot escape comparison.
    const splits = (await db.runAndReadAll(`
        SELECT min(trip_id) FROM (
            SELECT trip_id COLLATE "binary" AS trip_id,
                   ntile(16) OVER (ORDER BY trip_id COLLATE "binary") AS bucket
            FROM trips WHERE trip_id IS NOT NULL
        ) WHERE bucket > 1 GROUP BY bucket ORDER BY min(trip_id)
    `)).getRows().map(([trip]) => trip)
    const queryProfile = join(work, 'query-profile.json')
    const profile = queryProfile.replaceAll("'", "''")
    const limits = {system_peak_temp_dir_size: 0, system_peak_buffer_memory: 0, latency: 0}
    await db.run(`SET profiling_output = '${profile}'`)
    await db.run("SET enable_profiling = 'json'")
    for (let i = 0; i <= splits.length; i++) {
        const values = []
        const filters = []
        if (i !== 0) {
            filters.push('trip_id COLLATE "binary" >= ?')
            values.push(splits[i - 1])
        }
        if (i !== splits.length) {
            filters.push(i === 0 ? '(trip_id COLLATE "binary" < ? OR trip_id IS NULL)'
                                 : 'trip_id COLLATE "binary" < ?')
            values.push(splits[i])
        }
        const range = filters.length ? 'AND ' + filters.join(' AND ') : ''
        const departures = await db.stream(`
            SELECT trip_id, stop_sequence::VARCHAR, stop_id, day::VARCHAR,
                CASE WHEN departure % 1000000 = 0
                     THEN (departure // 1000000)::VARCHAR
                     ELSE 'fractional_us:' || departure::VARCHAR END
            FROM (
                SELECT trip_id, stop_sequence, stop_id, date::DATE AS day,
                       epoch_us(t_departure) AS departure
                FROM arrivals_departures
                WHERE t_departure IS NOT NULL AND coalesce(pickup_type::VARCHAR, 'regular') = 'regular'
                    ${range}
                ORDER BY trip_id COLLATE "binary" NULLS FIRST, stop_sequence, day
            )
        `, values)
        for await (const rows of departures.yieldRows()) {
            const lines = rows.map(row => {
                if (!row[0] || INVALID_ID_CHAR.test(row[0]) || !row[2] || INVALID_ID_CHAR.test(row[2])) {
                    throw new Error('departures require printable ASCII trip and stop IDs')
                }
                return row.join('\t') + '\n'
            })
            if (!process.stdout.write(lines.join(''))) {
                await once(process.stdout, 'drain')
            }
        }
        const metrics = JSON.parse(readFileSync(queryProfile, 'utf8'))
        unlinkSync(queryProfile)
        for (const key of PEAK_METRICS) {
            if (!Number.isSafeInteger(metrics[key]) || metrics[key] < 0) {
                throw new Error('invalid departure query profile: ' + key)
            }
            limits[key] = Math.max(limits[key], metrics[key])
        }
        if (!Number.isFinite(metrics.latency) || metrics.latency < 0) {
            throw new Error('invalid departure query profile: latency')
        }
        limits.latency += metrics.latency
        if (limits.system_peak_temp_dir_size > MAX_SORT_BYTES) {
            throw new Error('departure query exceeded the 512 MiB temporary storage allowance')
        }
    }
    db.disconnectSync()
    writeFileSync(join(work, 'profile.json'), JSON.stringify(limits))
}

main().catch(error => { console.error(error); process.exitCode = 1 })
