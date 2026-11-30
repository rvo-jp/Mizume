const {DuckDBInstance} = require(require.resolve('@duckdb/node-api', {paths: [process.argv[2]]}))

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
    } else {
        throw new Error("select a calendar or fare fixture")
    }
    db.disconnectSync()
}

main().catch(error => { console.error(error); process.exitCode = 1 })
