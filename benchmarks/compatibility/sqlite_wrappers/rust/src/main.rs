use rusqlite::{Connection, Error, Result, Row, ffi};
use std::{env, ffi::CStr, path::Path, ptr, time::Duration};

const INSERT: &str = "INSERT INTO jobs VALUES (2) RETURNING id";

fn sqlite_code(error: Error) -> i32 {
    match error {
        Error::SqliteFailure(status, _) => status.extended_code,
        other => panic!("unexpected wrapper error: {other}"),
    }
}

fn returning(path: &Path, locked: bool, observe_completion: bool) -> Result<()> {
    let writer = Connection::open(path)?;
    writer.busy_timeout(Duration::ZERO)?;
    writer.execute_batch(
        "PRAGMA journal_mode=DELETE; CREATE TABLE jobs(id INTEGER PRIMARY KEY); INSERT INTO jobs VALUES (1)",
    )?;
    let reader = Connection::open(path)?;
    let mut select = reader.prepare("SELECT id FROM jobs")?;
    let mut reading = select.query([])?;
    if locked {
        assert_eq!(reading.next()?.unwrap().get::<_, i32>(0)?, 1);
    }
    let mut seen = -1;
    let decode = |row: &Row<'_>| {
        seen = row.get::<_, i32>(0)?;
        Ok(seen)
    };
    let result = if observe_completion {
        writer.query_one(INSERT, [], decode)
    } else {
        writer.query_row(INSERT, [], decode)
    };
    let completion = match result {
        Ok(_) => ffi::SQLITE_OK,
        Err(error) => sqlite_code(error),
    };
    drop(reading);
    drop(select);
    drop(reader);
    writer.close().map_err(|(_, error)| error)?;
    println!("{seen} {completion}");
    Ok(())
}

fn retry_close() -> Result<()> {
    let connection = Connection::open_in_memory()?;
    // A native client can create a statement outside rusqlite's borrow tracking.
    let mut pending = ptr::null_mut();
    let prepared = unsafe {
        ffi::sqlite3_prepare_v2(
            connection.handle(),
            c"SELECT 7".as_ptr(),
            -1,
            &mut pending,
            ptr::null_mut(),
        )
    };
    assert_eq!(prepared, ffi::SQLITE_OK);
    let (connection, error) = connection
        .close()
        .expect_err("the native statement is live");
    let first = sqlite_code(error);
    assert_eq!(first, ffi::SQLITE_BUSY);
    assert_eq!(unsafe { ffi::sqlite3_step(pending) }, ffi::SQLITE_ROW);
    let value = unsafe { ffi::sqlite3_column_int(pending, 0) };
    assert_eq!(unsafe { ffi::sqlite3_finalize(pending) }, ffi::SQLITE_OK);
    connection.close().map_err(|(_, error)| error)?;
    println!("{first} {value} 0");
    Ok(())
}

fn main() -> Result<()> {
    let args: Vec<_> = env::args().collect();
    let version = unsafe { CStr::from_ptr(ffi::sqlite3_libversion()) };
    assert_eq!(version.to_str().unwrap(), args[1]);
    if args[2] == "retry" {
        retry_close()
    } else {
        returning(
            Path::new(&args[2]),
            args[3] == "lock",
            args[4] == "complete",
        )
    }
}
