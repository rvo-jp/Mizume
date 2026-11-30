const options = new Map([
    ['fare_products', '--fare-checker'],
    ['stop_times', '--stop-time-projector'],
])

function selection(names) {
    const checks = new Set(names)
    for (const name of checks) {
        if (!options.has(name)) throw new Error('unknown handoff check: ' + name)
    }
    return checks
}

async function saveChecks(db, checks) {
    await db.run('CREATE TABLE mizume_handoff_checks (name VARCHAR PRIMARY KEY)')
    for (const name of checks) {
        await db.run('INSERT INTO mizume_handoff_checks VALUES (?)', [name])
    }
}

async function savedChecks(db) {
    const result = await db.runAndReadAll(`
        SELECT table_name FROM information_schema.tables
        WHERE table_schema = 'main' AND table_name IN ('mizume_handoff_checks', 'mizume_fare_products')
    `)
    const tables = new Set(result.getRows().map(([name]) => name))
    const approved = tables.has('mizume_handoff_checks')
        ? await db.runAndReadAll('SELECT name FROM mizume_handoff_checks')
        : null
    const checks = selection(approved?.getRows().map(([name]) => name) ?? [])
    // A database produced before the check table used this table to retain fares.
    if (tables.has('mizume_fare_products')) checks.add('fare_products')
    return checks
}

function requireRetained(previous, requested) {
    for (const name of previous) {
        if (!requested.has(name)) {
            throw new Error('use ' + options.get(name) + ' to retain the ' + name + ' check')
        }
    }
}

module.exports = {selection, saveChecks, savedChecks, requireRetained}
