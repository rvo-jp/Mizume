use sqlx::{Connection, SqliteConnection};

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let database = std::env::args().nth(1).unwrap();
    let mut connection = SqliteConnection::connect(&database).await?;
    let id = 2_i64;
    let title = "Daily";
    sqlx::query!("INSERT INTO reports (id, title) VALUES (?1, ?2)", id, title)
        .execute(&mut connection)
        .await?;
    let title = sqlx::query_scalar!("SELECT title FROM reports WHERE id = ?1", id)
        .fetch_one(&mut connection)
        .await?;
    println!("{title}");

    if std::env::args().nth(2).as_deref() == Some("legacy") {
        let units = sqlx::query_scalar::<_, i64>("SELECT units FROM reports WHERE id = ?1")
            .bind(id)
            .fetch_one(&mut connection)
            .await?;
        println!("{units}");
    }
    Ok(())
}
