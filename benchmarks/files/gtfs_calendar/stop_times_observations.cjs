const {once} = require('node:events')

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

async function writeStopTimes(db) {
    const rows = await db.stream(`
        SELECT '"' || replace(trip_id, '"', '""') || '"' AS trip_key, stop_sequence,
            '"' || replace(COALESCE(stop_id, ''), '"', '""') || '"',
            ${serviceSeconds('arrival_time')}, ${serviceSeconds('departure_time')}
        FROM stop_times ORDER BY encode(trip_key), stop_sequence
    `)
    for await (const batch of rows.yieldRows()) {
        let values = ''
        for (const row of batch) {
            if (!row[0] || row[0] === '""' || /[\t\r\n]/.test(row[0]) || /[\t\r\n]/.test(row[2])) {
                throw new Error('invalid stop identity: ' + row[0])
            }
            values += 'stop\t' + row.join('\t') + '\n'
        }
        if (!process.stdout.write(values)) await once(process.stdout, 'drain')
    }
}

module.exports = {writeStopTimes}
