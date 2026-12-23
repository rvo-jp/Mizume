use std::{
    collections::{BTreeMap, btree_map::Entry},
    error::Error,
    fs,
    path::Path,
};

use serde::Deserialize;
use serde_json::Value;
use sqlx::sqlite::SqliteConnectOptions;
use sqlx::{Connection, Executor, SqliteConnection};

#[derive(Deserialize)]
struct Record {
    db_name: String,
    query: String,
    describe: Value,
}

fn snapshot(directory: &Path) -> Result<Vec<Record>, Box<dyn Error>> {
    let mut records = Vec::new();
    for entry in fs::read_dir(directory)? {
        let entry = entry?;
        let name = entry.file_name();
        let Some(name) = name.to_str() else { continue };
        if !name.starts_with("query-") || !name.ends_with(".json") {
            continue;
        }
        let record: Record = serde_json::from_slice(&fs::read(entry.path())?)?;
        if record.db_name != "SQLite" {
            return Err("metadata from a non-SQLite database".into());
        }
        records.push(record);
    }
    if records.is_empty() {
        return Err("no query records".into());
    }
    records.sort_by(|a, b| a.query.cmp(&b.query));
    Ok(records)
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<(), Box<dyn Error>> {
    let mut args = std::env::args_os().skip(1);
    let database = args.next().ok_or("expected a SQLite database file")?;
    let options = SqliteConnectOptions::new()
        .filename(database)
        .read_only(true);
    let mut connection = SqliteConnection::connect_with(&options).await?;
    let mut observed = BTreeMap::new();
    for directory in args {
        let directory = Path::new(&directory);
        let mut same = 0;
        let mut changed = 0;
        let mut unavailable = 0;
        for record in snapshot(directory)? {
            let prepared = match observed.entry(record.query) {
                Entry::Occupied(entry) => entry.into_mut(),
                Entry::Vacant(entry) => {
                    let actual = connection
                        .describe(entry.key())
                        .await
                        .ok()
                        .map(serde_json::to_value)
                        .transpose()?;
                    entry.insert(actual)
                }
            };
            match prepared {
                Some(metadata) if *metadata == record.describe => same += 1,
                Some(_) => changed += 1,
                None => unavailable += 1,
            }
        }
        println!(
            "{} same={same} changed={changed} unavailable={unavailable}",
            directory
                .file_name()
                .and_then(|name| name.to_str())
                .unwrap_or("release")
        );
    }
    println!("describe calls={}", observed.len());
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn describing_an_expression_can_depend_on_the_data() {
        let mut sqlite = SqliteConnection::connect("sqlite::memory:").await.unwrap();
        sqlite
            .execute("CREATE TABLE reports (title TEXT NOT NULL, units INTEGER NOT NULL)")
            .await
            .unwrap();
        sqlite
            .execute("INSERT INTO reports VALUES ('Daily', 42)")
            .await
            .unwrap();
        let query = "SELECT CASE WHEN units = 42 THEN title ELSE units END AS label FROM reports";
        let before = serde_json::to_value(sqlite.describe(query).await.unwrap()).unwrap();

        sqlite
            .execute("UPDATE reports SET units = 43")
            .await
            .unwrap();
        let after = serde_json::to_value(sqlite.describe(query).await.unwrap()).unwrap();
        assert_eq!(before["columns"][0]["type_info"], "Text");
        assert_eq!(after["columns"][0]["type_info"], "Integer");
    }
}
