use futures_util::{Stream, StreamExt};
use sqlx::{
    ConnectOptions, Connection, Either, Row, SqliteConnection, sqlite::SqliteConnectOptions,
};
use std::{path::Path, time::Duration};

const EVENT_LIMIT: usize = 6;

fn error_event(error: sqlx::Error) -> String {
    let sqlx::Error::Database(details) = error else {
        panic!("expected a SQLite result error, received {error}");
    };
    format!("error:{}", details.code().expect("SQLite error code"))
}

async fn events<T>(
    mut stream: impl Stream<Item = Result<T, sqlx::Error>> + Unpin,
    observe: impl Fn(T) -> String,
) -> Vec<String> {
    let mut observed = Vec::new();
    for _ in 0..EVENT_LIMIT {
        let Some(item) = stream.next().await else {
            observed.push("end".into());
            return observed;
        };
        observed.push(item.map_or_else(error_event, &observe));
    }
    observed.push("limit".into());
    observed
}

async fn run(path: &Path, api: &str, sql: &str) -> sqlx::Result<(String, Vec<String>)> {
    let mut db: SqliteConnection = SqliteConnectOptions::new()
        .filename(path)
        .create_if_missing(true)
        .connect()
        .await?;
    let version: String = sqlx::query_scalar("SELECT sqlite_version()")
        .fetch_one(&mut db)
        .await?;
    sqlx::raw_sql("CREATE TABLE jobs(id INTEGER PRIMARY KEY); INSERT INTO jobs VALUES (1);")
        .execute(&mut db)
        .await?;
    let query = sqlx::raw_sql(sql);
    let observed = match api {
        "fetch_many" => {
            events(query.fetch_many(&mut db), |item| match item {
                Either::Left(done) => format!("changes:{}", done.rows_affected()),
                Either::Right(row) => format!("row:{}", row.get::<i64, _>(0)),
            })
            .await
        }
        "fetch" => {
            events(query.fetch(&mut db), |row| {
                format!("row:{}", row.get::<i64, _>(0))
            })
            .await
        }
        "execute_many" => {
            events(query.execute_many(&mut db), |done| {
                format!("changes:{}", done.rows_affected())
            })
            .await
        }
        "fetch_all" => match query.fetch_all(&mut db).await {
            Ok(rows) => rows
                .into_iter()
                .map(|row| format!("row:{}", row.get::<i64, _>(0)))
                .collect(),
            Err(error) => vec![error_event(error)],
        },
        "fetch_optional" => match sqlx::Executor::fetch_optional(&mut db, query).await {
            Ok(Some(row)) => vec![format!("row:{}", row.get::<i64, _>(0))],
            Ok(None) => vec!["none".into()],
            Err(error) => vec![error_event(error)],
        },
        _ => panic!("unknown SQLx entry {api}"),
    };
    // Deliberately drop one committed row without altering the observed SQLx results.
    #[cfg(feature = "lose-state")]
    sqlx::query("DELETE FROM jobs WHERE id = 4")
        .execute(&mut db)
        .await?;
    db.close().await?;
    Ok((version, observed))
}

pub fn observe(path: &Path, api: &str, sql: &str) -> sqlx::Result<(String, Vec<String>)> {
    tokio::runtime::Builder::new_current_thread()
        .enable_time()
        .build()
        .expect("create a local runtime")
        .block_on(async {
            tokio::time::timeout(Duration::from_secs(4), run(path, api, sql))
                .await
                .expect("bounded SQLx observation timed out")
        })
}
