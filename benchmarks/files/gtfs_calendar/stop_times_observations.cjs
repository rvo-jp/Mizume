const {once} = require('node:events')
const {DuckDBInstance} = require(require.resolve('@duckdb/node-api', {paths: [process.argv[2]]}))

// The interval may combine calendar units with elapsed time. For this profile
// the stored value must be a nonnegative, whole number of elapsed seconds.
function serviceSeconds(column) {
    return `
        CASE WHEN ${column} IS NULL THEN ''
             WHEN extract(YEAR FROM ${column}) <> 0 OR extract(MONTH FROM ${column}) <> 0
               OR extract(DAY FROM ${column}) <> 0 OR extract(MICROSECONDS FROM ${column}) % 1000000 <> 0
               OR extract(HOUR FROM ${column}) < 0 OR extract(MINUTE FROM ${column}) < 0
               OR extract(MICROSECONDS FROM ${column}) < 0 THEN 'invalid_interval'
             ELSE CAST(
                 extract(HOUR FROM ${column}) * 3600 + extract(MINUTE FROM ${column}) * 60
                 + (extract(MICROSECONDS FROM ${column}) // 1000000) AS VARCHAR
             )
        END
    `
}

async function changeUnit(db) {
    const selection = await db.runAndReadAll(`
        SELECT trip_id, stop_sequence FROM stop_times
        WHERE arrival_time = INTERVAL '24:00:00' AND extract(DAY FROM arrival_time) = 0
        ORDER BY trip_id, stop_sequence LIMIT 1
    `)
    const [key] = selection.getRows()
    if (!key) throw new Error("expected an arrival at 24:00:00")
    const update = "UPDATE stop_times SET arrival_time = ?::INTERVAL WHERE trip_id = ? AND stop_sequence = ?"
    await db.run(update, ['1 day', ...key])
    const observed = await db.runAndReadAll(`
        SELECT CAST(arrival_time AS VARCHAR) FROM stop_times WHERE trip_id = ? AND stop_sequence = ?
    `, key)
    const [[direct_update]] = observed.getRows()
    if (direct_update !== '1 day') {
        // DuckDB may treat intervals with identical elapsed seconds as equal
        // for an update. Make the change through a value with different seconds.
        await db.run(update, ['23:59:59', ...key])
        await db.run(update, ['1 day', ...key])
    }
    const stored = await db.runAndReadAll(
        "SELECT extract(DAY FROM arrival_time) FROM stop_times WHERE trip_id = ? AND stop_sequence = ?", key,
    )
    const [[days]] = stored.getRows()
    if (days !== 1n) throw new Error("expected the stored calendar unit to differ")
    await db.run("LOAD icu")
    await db.run("SET TimeZone = 'America/New_York'")
    const result = await db.runAndReadAll(`
        SELECT CAST(TIMESTAMPTZ '2025-03-08 12:00:00-05:00' + INTERVAL '1 day' AS VARCHAR),
            CAST(TIMESTAMPTZ '2025-03-08 12:00:00-05:00' + INTERVAL '24:00:00' AS VARCHAR),
            epoch(INTERVAL '1 day') = epoch(INTERVAL '24:00:00')
    `)
    const [[calendar_day, time_of_day, same_epoch]] = result.getRows()
    console.log(JSON.stringify({ calendar_day, time_of_day, same_epoch, changed: 1, direct_update }))
}

async function main() {
    const mutate = process.argv[4] === 'change-unit'
    const options = mutate ? {} : {access_mode: 'READ_ONLY'}
    const db = await (await DuckDBInstance.create(process.argv[3], options)).connect()
    try {
        if (mutate) {
            await changeUnit(db)
            return
        }
        const rows = await db.stream(`
            SELECT trip_id, stop_sequence, COALESCE(stop_id, ''),
                ${serviceSeconds('arrival_time')}, ${serviceSeconds('departure_time')}
            FROM stop_times ORDER BY trip_id, stop_sequence
        `)
        for await (const batch of rows.yieldRows()) {
            const values = batch.map(row => row.join('\t') + '\n').join('')
            if (!process.stdout.write(values)) await once(process.stdout, 'drain')
        }
    } finally {
        db.disconnectSync()
    }
}

main().catch(error => { console.error(error); process.exitCode = 1 })
