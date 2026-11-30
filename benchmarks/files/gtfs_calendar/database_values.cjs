const {selection, savedChecks, requireRetained} = require('./handoff_checks.cjs')
const {writeStopTimes} = require('./stop_times_observations.cjs')
const {once} = require('node:events')
const {DuckDBInstance} = require(require.resolve('@duckdb/node-api', {paths: [process.argv[2]]}))

async function main() {
    const db = await (await DuckDBInstance.create(process.argv[3], {access_mode: 'READ_ONLY'})).connect()
    const args = process.argv.slice(4)
    const previous = args[0] === 'check-destination'
    const checks = selection(previous ? args.slice(1) : args)
    const recorded = await savedChecks(db)
    if (previous) {
        requireRetained(recorded, checks)
        db.disconnectSync()
        return
    }
    if (recorded.size !== checks.size || [...checks].some(name => !recorded.has(name))) {
        throw new Error('the candidate does not contain exactly the requested checks')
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
    const days = await db.stream(`
        SELECT service_id, CASE WHEN "date" = date_trunc('day', "date")
            THEN CAST("date" AS DATE)::VARCHAR ELSE 'invalid_service_day' END
        FROM service_days ORDER BY encode(service_id), "date"
    `)
    for await (const rows of days.yieldRows()) {
        let batch = ''
        for (const [service, day] of rows) {
            if (!service || /[\t\r\n]/.test(service)) throw new Error('invalid service ID: ' + service)
            batch += 'service_day\t' + service + '\t' + day + '\n'
        }
        if (!process.stdout.write(batch)) await once(process.stdout, 'drain')
    }
    if (checks.has('fare_products')) {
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
    if (checks.has('stop_times')) await writeStopTimes(db)
    db.disconnectSync()
}

main().catch(error => { console.error(error); process.exitCode = 1 })
