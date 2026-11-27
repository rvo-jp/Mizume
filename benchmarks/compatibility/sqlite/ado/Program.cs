using System.Reflection;
using System.Runtime.InteropServices;
using System.Text.Json;
using Microsoft.Data.Sqlite;
using SQLitePCL;

var sqlite = args[0];
NativeLibrary.SetDllImportResolver(typeof(SQLite3Provider_sqlite3).Assembly, (name, _, _) =>
    name == "sqlite3" ? NativeLibrary.Load(sqlite) : IntPtr.Zero);
raw.SetProvider(new SQLite3Provider_sqlite3());

var operation = args[1];
var locked = args[2] == "locked";
var path = args[3];
var version = typeof(SqliteConnection).Assembly.GetCustomAttribute<AssemblyInformationalVersionAttribute>()!
    .InformationalVersion.Split('+')[0];

using var writer = Open(path);
var sqliteVersion = Scalar(writer, "SELECT sqlite_version()") as string;
ExecuteSetup(writer);
using var reader = Open(path);
using var read = reader.CreateCommand();
read.CommandText = "SELECT id FROM jobs";
using var rows = locked ? read.ExecuteReader() : null;
if (rows is not null && (!rows.Read() || rows.GetInt32(0) != 1))
    throw new InvalidOperationException("expected the first row to hold a shared lock");

int? value = null;
var status = 0;
var phase = "begin";
string? failedAt = null;
try
{
    using var transaction = operation == "scalar_with_transaction" ? writer.BeginTransaction() : null;
    using var insert = writer.CreateCommand();
    insert.Transaction = transaction;
    insert.CommandText = "INSERT INTO jobs VALUES (2) RETURNING id";
    phase = "execute";
    var result = operation switch
    {
        "scalar" or "scalar_with_transaction" => Convert.ToInt32(insert.ExecuteScalar()),
        "non_query" => insert.ExecuteNonQuery(),
        "reader" => ReadResult(insert, complete: false, ref phase),
        "reader_to_completion" => ReadResult(insert, complete: true, ref phase),
        _ => throw new ArgumentException("unknown execution method")
    };
    if (transaction is not null)
    {
        phase = "commit";
        transaction.Commit();
    }
    value = result;
}
catch (SqliteException error)
{
    value = null;
    status = error.SqliteErrorCode;
    failedAt = phase;
}
Console.WriteLine(JsonSerializer.Serialize(new { version, sqliteVersion, value, status, failed_at = failedAt }));

static SqliteConnection Open(string path)
{
    var config = new SqliteConnectionStringBuilder { DataSource = path, Pooling = false, DefaultTimeout = 1 };
    var connection = new SqliteConnection(config.ToString());
    connection.Open();
    return connection;
}

static object? Scalar(SqliteConnection connection, string sql)
{
    using var command = connection.CreateCommand();
    command.CommandText = sql;
    return command.ExecuteScalar();
}

static void ExecuteSetup(SqliteConnection connection)
{
    using var command = connection.CreateCommand();
    command.CommandText = "PRAGMA journal_mode=DELETE; CREATE TABLE jobs(id INTEGER PRIMARY KEY); INSERT INTO jobs VALUES (1);";
    command.ExecuteNonQuery();
}

static int ReadResult(SqliteCommand command, bool complete, ref string phase)
{
    using var rows = command.ExecuteReader();
    phase = "read";
    if (!rows.Read())
        throw new InvalidOperationException("expected the INSERT to return its ID");
    int id = rows.GetInt32(0);
    if (complete && rows.Read())
        throw new InvalidOperationException("expected exactly one returned row");
    phase = "dispose";
    return id;
}
