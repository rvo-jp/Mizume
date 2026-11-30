const {join} = require('node:path')

const [source] = process.argv.slice(2)
const {DuckDBInstance} = require(require.resolve('@duckdb/node-api', {paths: [source]}))
const calendarDates = require(join(source, 'lib/calendar_dates.js'))
const RUN = require(join(source, 'lib/run.js'))
const GET = require(join(source, 'lib/get.js'))

async function main() {
    const instance = await DuckDBInstance.create(':memory:')
    const connection = await instance.connect()
    const db = {
        [RUN]: sql => connection.run(sql),
        [GET]: async sql => (await connection.runAndReadAll(sql)).getRowObjects(),
    }
    const state = {nrOfRowsByName: new Map()}
    await connection.run('BEGIN')
    try {
        await calendarDates(db, 'input.csv', {}, state)
        await connection.run('COMMIT')
    } catch (error) {
        await connection.run('ROLLBACK')
        const [row] = await db[GET](
            "SELECT count(*) AS tables FROM information_schema.tables WHERE table_name = 'calendar_dates'",
        )
        console.log(JSON.stringify({
            accepted: false,
            tables_after_rollback: Number(row.tables),
            message: error.message.split('\n')[0],
        }))
        return
    }
    const groups = await db[GET](
        'SELECT exception_type::VARCHAR AS exception, count(*) AS records FROM calendar_dates GROUP BY 1 ORDER BY 1',
    )
    console.log(JSON.stringify({
        accepted: true,
        count: Number(state.nrOfRowsByName.get('calendar_dates')),
        groups: Object.fromEntries(groups.map(row => [row.exception, Number(row.records)])),
    }))
}
main().catch(error => { console.error(error); process.exitCode = 1 })
