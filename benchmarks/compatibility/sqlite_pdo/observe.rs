use rusqlite::Connection;

fn main() -> rusqlite::Result<()> {
    let mut args = std::env::args().skip(1);
    let path = args.next().expect("database path");
    if path == "version" {
        println!("{}", rusqlite::version());
        return Ok(());
    }
    let seeded = args.next().expect("seed flag") == "1";
    let database = Connection::open(path)?;
    database.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY)", [])?;
    if seeded {
        database.execute("INSERT INTO jobs VALUES (1)", [])?;
    }

    let mut statement = database.prepare("INSERT INTO jobs VALUES (?)")?;
    let statuses: Vec<_> = args
        .map(|key| {
            let key: i32 = key.parse().expect("integer key");
            let status = match statement.execute([key]) {
                Ok(1) => 0,
                Ok(count) => panic!("expected one inserted row, got {count}"),
                Err(error) => error.sqlite_error().expect("SQLite error").extended_code & 255,
            };
            status.to_string()
        })
        .collect();
    println!("{}", statuses.join(","));
    Ok(())
}
