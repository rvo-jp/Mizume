const {writeStopTimes} = require('./stop_times_observations.cjs')
const {once} = require('node:events')
const {DuckDBInstance} = require(require.resolve('@duckdb/node-api', {paths: [process.argv[2]]}))

async function main() {
    const db = await (await DuckDBInstance.create(process.argv[3], {access_mode: 'READ_ONLY'})).connect()
    if (process.argv[4] === 'check-destination') {
        const saved = await db.runAndReadAll(`
            SELECT COUNT(*) FROM information_schema.tables
            WHERE table_schema = 'main' AND table_name = 'mizume_fare_products'
        `)
        const [[count]] = saved.getRows()
        db.disconnectSync()
        if (count !== 0n) {
            throw new Error('use --fare-checker to retain the fares in the destination')
        }
        return
    }
    await db.run('LOAD spatial')
    const result = await db.stream(`
        SELECT shape_id, ST_AsWKB(shape) AS geometry
        FROM shapes ORDER BY shape_id
    `)
    const coordinates = Buffer.alloc(16)
    for await (const rows of result.yieldRows()) {
        let batch = ''
        for (const [shape, geometry] of rows) {
            const bytes = geometry?.bytes
            if (!bytes || bytes.length < 9 || ![0, 1].includes(bytes[0]) || /[\t\r\n]/.test(shape)) {
                throw new Error('invalid WKB geometry: ' + shape)
            }
            const littleEndian = bytes[0] === 1
            const readInteger = (littleEndian ? bytes.readUInt32LE : bytes.readUInt32BE).bind(bytes)
            const readCoordinate = (littleEndian ? bytes.readDoubleLE : bytes.readDoubleBE).bind(bytes)
            const count = readInteger(5)
            if (readInteger(1) !== 2 || count === 0 || bytes.length !== 9 + count * 16) {
                throw new Error('expected a nonempty two-dimensional linestring: ' + shape)
            }
            for (let index = 0; index < count; index++) {
                const offset = 9 + index * 16
                const longitude = readCoordinate(offset)
                const latitude = readCoordinate(offset + 8)
                if (!Number.isFinite(longitude) || !Number.isFinite(latitude)) {
                    throw new Error('non-finite shape coordinate: ' + shape)
                }
                coordinates.writeDoubleBE(longitude, 0)
                coordinates.writeDoubleBE(latitude, 8)
                batch += 'shape\t' + shape + '\t' + (index + 1) + '\t' + coordinates.toString('hex') + '\n'
            }
        }
        if (!process.stdout.write(batch)) await once(process.stdout, 'drain')
    }
    const calendar = await db.stream(`
        SELECT service_id, strftime("date", '%Y-%m-%d'), exception_type::VARCHAR
        FROM calendar_dates ORDER BY service_id, "date"
    `)
    const kinds = new Map([['added', 1], ['removed', 2]])
    for await (const rows of calendar.yieldRows()) {
        let batch = ''
        for (const [service, day, exception] of rows) {
            const kind = kinds.get(exception)
            if (!service || /[\t\r\n]/.test(service) || kind === undefined) {
                throw new Error('invalid calendar exception: ' + service)
            }
            batch += 'calendar\t' + service + '\t' + day + '\t' + kind + '\n'
        }
        if (!process.stdout.write(batch)) await once(process.stdout, 'drain')
    }
    const observations = process.argv.slice(4)
    if (observations.includes('include-fares')) {
        const fares = await db.stream(`
            SELECT fare_product_id, rider_category_id, fare_media_id, fare_product_name,
                currency, CAST(amount_cents AS VARCHAR)
            FROM mizume_fare_products ORDER BY fare_product_id, rider_category_id, fare_media_id
        `)
        for await (const rows of fares.yieldRows()) {
            const batch = rows.map(row => 'fare\t' + JSON.stringify(row) + '\n').join('')
            if (!process.stdout.write(batch)) await once(process.stdout, 'drain')
        }
    }
    if (observations.includes('include-stop-times')) await writeStopTimes(db)
    db.disconnectSync()
}

main().catch(error => { console.error(error); process.exitCode = 1 })
