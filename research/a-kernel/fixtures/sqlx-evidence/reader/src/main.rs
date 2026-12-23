use sqlx::{Connection, SqliteConnection};

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let database = std::env::args().nth(1).unwrap();
    let mut connection = SqliteConnection::connect(&database).await?;
    let id = 2_i64;
    let title = sqlx::query_scalar!("SELECT title FROM reports WHERE id = ?1", id)
        .fetch_one(&mut connection)
        .await?;
    let units = sqlx::query_scalar!("SELECT units FROM reports WHERE id = ?1", id)
        .fetch_one(&mut connection)
        .await?;
    println!("{title}:{units}");
    Ok(())
}
