const {DuckDBInstance} = require(require.resolve('@duckdb/node-api', {paths: [process.argv[2]]}))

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
    const db = await (await DuckDBInstance.create(process.argv[3])).connect()
    if (process.argv[4] === 'calendar') {
        await db.run(`
            UPDATE calendar_dates
            SET exception_type = CASE WHEN exception_type = 'added' THEN 'removed' ELSE 'added' END
            WHERE (service_id, "date") = (
                SELECT (service_id, "date") FROM calendar_dates ORDER BY service_id, "date" LIMIT 1
            )
        `)
    } else if (process.argv[4] === 'fare') {
        await db.run(`
            UPDATE mizume_fare_products
            SET amount_cents = amount_cents + 1
            WHERE (fare_product_id, rider_category_id, fare_media_id) = (
                SELECT (fare_product_id, rider_category_id, fare_media_id)
                FROM mizume_fare_products
                ORDER BY fare_product_id, rider_category_id, fare_media_id LIMIT 1
            )
        `)
    } else if (process.argv[4] === 'stop-time') {
        await changeUnit(db)
    } else {
        throw new Error("select a calendar, fare, or stop-time fixture")
    }
    db.disconnectSync()
}

main().catch(error => { console.error(error); process.exitCode = 1 })
