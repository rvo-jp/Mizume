const {DuckDBInstance} = require(require.resolve('@duckdb/node-api', {paths: [process.argv[2]]}))

async function main() {
    const db = await (await DuckDBInstance.create(process.argv[3])).connect()
    try {
        await db.run(`
            CREATE TABLE mizume_fare_products (
                fare_product_id VARCHAR CHECK (fare_product_id <> ''),
                rider_category_id VARCHAR,
                fare_media_id VARCHAR,
                fare_product_name VARCHAR NOT NULL,
                currency VARCHAR NOT NULL CHECK (currency = 'USD'),
                amount_cents UBIGINT NOT NULL,
                PRIMARY KEY (fare_product_id, rider_category_id, fare_media_id)
            )
        `)
        await db.run(`
            INSERT INTO mizume_fare_products
            SELECT fare_product_id, COALESCE(rider_category_id, ''), COALESCE(fare_media_id, ''),
                COALESCE(fare_product_name, ''), currency, (CAST(amount AS DECIMAL(20, 2)) * 100)::UBIGINT
            FROM read_csv(?, header = true, delim = ',', quote = '"', escape = '"', all_varchar = true)
        `, [process.argv[4]])
    } finally {
        db.disconnectSync()
    }
}

main().catch(error => { console.error(error); process.exitCode = 1 })
